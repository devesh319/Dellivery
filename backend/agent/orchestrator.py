"""Phase 3 service entry points. Each method returns customer-visible messages."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Callable
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from backend.agent import state_machine as rules
from backend.agent.brand_policy import ALL_ACTIONS, OPENER_ACTIONS, brand_policy
from backend.agent.extractor import Extractor
from backend.agent.prompts import OPENERS, REPLIES, localized
from backend.config import Settings
from backend.db import shipment_upsert, write_transaction
from backend.models import Conversation, Message, Shipment, TimelineEvent
from backend.safety.pii import is_opt_out, mask_pii
from backend.tms.client import NDREvent, TMSClient

CONTACT_SUPPRESSED = ("opted_out", "stopping")

class PendingTMSWrite(RuntimeError):
    """An authorized write is durable and needs a retry."""


class TMSUnavailable(RuntimeError):
    """The chat has no configured TMS connection."""


def _event(db: Session, chat: Conversation, kind: str, *, tms_http_status: int | None = None) -> None:
    db.add(TimelineEvent(shipment_id=chat.shipment_id, conversation_id=chat.id,
                         event_type=kind, tms_http_status=tms_http_status))


def _transition(db: Session, chat: Conversation, status: str) -> None:
    if chat.status != status:
        _event(db, chat, f"state:{chat.status}->{status}")
        chat.status = status


def _update_language(chat: Conversation, language: str | None) -> None:
    if language is not None:
        brand = brand_policy(chat.shipment.brand)
        chat.language = brand.language_for(language) if brand is not None else language


def _message(chat: Conversation, role: str, safe: str, original: str, owner: str | None) -> Message:
    message = Message(conversation_id=chat.id, role=role, text=safe)
    if owner and original != safe:
        message.customer_text = original
        message.transcript_owner = owner
    return message


def _mask(chat: Conversation, text: str) -> str:
    draft = chat.draft or {}
    return mask_pii(text, private_values=(
        *(chat.private_values or ()), chat.city or "",
        *(draft.get(field, "") for field in ("line1", "landmark", "city", "pincode")),
    ))


def _reply(db: Session, chat: Conversation, key: str, details: str = "", *, owner: str | None = None) -> list[str]:
    brand = brand_policy(chat.shipment.brand)
    variants = REPLIES[key]
    language = chat.language
    if brand is not None:
        language = brand.language_for(language)
        if key == "redirect" and not ALL_ACTIONS.issubset(brand.allowed_actions):
            variants = REPLIES["ask_delivery"]
        elif key == "policy" and not {"reattempt", "rto"}.issubset(brand.allowed_actions):
            variants = REPLIES["policy_limits"]
    template = localized(variants, language)
    # The private read-back goes to the customer only. The transcript is redacted.
    transcript = template.format(details="[address]" if key == "confirm_address" else details)
    reply = template.format(details=details)
    db.add(_message(chat, "agent", transcript, reply, owner))
    _event(db, chat, f"reply:{key}")
    return [reply]


def _suppression(db: Session, shipment_id: int) -> Conversation | None:
    return db.scalars(select(Conversation).where(
        Conversation.shipment_id == shipment_id,
        Conversation.status.in_(CONTACT_SUPPRESSED),
    ).limit(1)).first()


class Orchestrator:
    def __init__(self, engine: Engine, tms: TMSClient | None, *, settings: Settings | None = None,
                 extractor: Extractor | None = None, today: Callable[[], date] | None = None,
                 transcript_owner: str | None = None):
        self.transcript_owner = transcript_owner
        self.engine = engine
        self._tms = tms
        self.settings = settings or Settings()
        self.extractor = extractor or Extractor(self.settings)
        self.today = today or (lambda: datetime.now(ZoneInfo("Asia/Kolkata")).date())

    @property
    def tms(self) -> TMSClient:
        if self._tms is None:
            raise TMSUnavailable
        return self._tms

    async def start(self, shipment_id: int, ndr_id: str, language: str, *,
                    city: str | None = None) -> tuple[int, list[str]]:
        if not ndr_id.strip():
            raise ValueError("An NDR ID is required")
        async with write_transaction(self.engine, shipment_id=shipment_id) as db:
            shipment = db.get(Shipment, shipment_id)
            if shipment is None:
                raise LookupError("Unknown shipment")
            return self._start(db, shipment, ndr_id, language, city)

    async def start_eval(self, event: NDREvent, key: str) -> tuple[int, list[str]]:
        return await self._start_from_feed(event, eval_key=key)

    async def start_outreach(self, event: NDREvent) -> tuple[int, list[str]]:
        return await self._start_from_feed(event, automatic=True)

    async def _start_from_feed(self, event: NDREvent, *, eval_key: str | None = None,
                               automatic: bool = False) -> tuple[int, list[str]]:
        if not event.ndr_id or not event.ndr_id.strip():
            raise ValueError("An NDR ID is required")
        async with write_transaction(self.engine) as db:
            stmt = shipment_upsert(self.engine.dialect.name).values(
                awb=event.awb, brand=event.brand, reason_code=event.reason_code, status=event.status or "open")
            shipment_id = db.scalar(stmt.returning(Shipment.id))
            # The upsert locks the shipment, including when eval and polling start it together.
            configured_key = self.settings.tms_api_key.get_secret_value()
            tenant_key = configured_key if automatic else eval_key
            chats = select(Conversation.id).where(
                Conversation.shipment_id == shipment_id,
                Conversation.eval_tms_api_key.is_distinct_from(tenant_key),
            )
            if automatic or (configured_key and tenant_key == configured_key):
                chats = chats.where(Conversation.eval_tms_api_key.is_not(None))
            other_tenant = db.scalar(chats.limit(1))
            if other_tenant is not None:
                raise PermissionError("Shipment already belongs to another eval credential")
            shipment = db.get(Shipment, shipment_id)
            preferred_language = event.customer.preferred_language if event.customer else None
            address_city = event.address.city if event.address else None
            known_values = (
                event.customer.name if event.customer else None,
                event.address.line1 if event.address else None,
                event.address.pincode if event.address else None,
            )
            return self._start(db, shipment, event.ndr_id, event.language or preferred_language or "en",
                               event.city or address_city,
                               eval_key=eval_key, attempted_at=event.attempted_at,
                               automatic=automatic,
                               private_values=[str(value).strip() for value in known_values
                                               if value is not None and str(value).strip()])

    def _start(self, db: Session, shipment: Shipment, ndr_id: str, language: str,
               city: str | None, *, eval_key: str | None = None,
               attempted_at: datetime | None = None, automatic: bool = False,
               private_values: list[str] | None = None) -> tuple[int, list[str]]:
        if attempted_at is not None:
            attempted_at = (attempted_at.replace(tzinfo=UTC) if attempted_at.tzinfo is None
                            else attempted_at.astimezone(UTC))
        existing = _suppression(db, shipment.id) or db.scalar(select(Conversation).where(
            Conversation.shipment_id == shipment.id, Conversation.ndr_id == ndr_id))
        if existing:
            if existing.ndr_id == ndr_id and attempted_at is not None and existing.attempted_at is None:
                existing.attempted_at = attempted_at
            if existing.ndr_id == ndr_id and private_values and not existing.private_values:
                existing.private_values = private_values
            if eval_key is not None and existing.eval_tms_api_key is None:
                existing.eval_tms_api_key = eval_key
                if existing.automatic_outreach and existing.status == "open":
                    opener = db.scalar(select(Message.text).where(
                        Message.conversation_id == existing.id, Message.role == "agent"
                    ).order_by(Message.id).limit(1))
                    return existing.id, [opener] if opener else []
            return existing.id, []
        brand = brand_policy(shipment.brand)
        variants = OPENERS.get(shipment.reason_code, REPLIES["redirect"])
        if brand is not None:
            language = brand.language_for(language)
            offered = OPENER_ACTIONS.get(shipment.reason_code, ALL_ACTIONS)
            if not offered.issubset(brand.allowed_actions):
                variants = REPLIES["ask_delivery"]
        due_at = (datetime.now(UTC) + timedelta(seconds=self.settings.no_reply_reminder_seconds)
                  if automatic else None)
        chat = Conversation(shipment_id=shipment.id, ndr_id=ndr_id, language=language, city=city,
                            eval_tms_api_key=eval_key, attempted_at=attempted_at,
                            automatic_outreach=automatic, reminder_due_at=due_at, private_values=private_values)
        db.add(chat)
        db.flush()
        opener = localized(variants, language)
        db.add(Message(conversation_id=chat.id, role="agent", text=opener))
        _event(db, chat, "state:created->open")
        _event(db, chat, "reply:opener")
        if eval_key is not None or automatic:
            _event(db, chat, "OUTREACH_SENT")
        return chat.id, [opener]

    async def no_reply(self, chat_id: int, *, now: datetime | None = None) -> list[str]:
        async with write_transaction(self.engine, chat_id=chat_id) as db:
            chat = db.get(Conversation, chat_id)
            if chat is None:
                raise LookupError("Unknown conversation")
            if chat.automatic_outreach:
                due_at = chat.reminder_due_at
                if now is None or due_at is None:
                    return []
                if due_at.tzinfo is None:  # SQLite stores the UTC timestamp without its offset.
                    due_at = due_at.replace(tzinfo=UTC)
                if due_at > now:
                    return []
            elif now is not None:
                return []
            if (_suppression(db, chat.shipment_id) or chat.status in rules.TERMINAL
                    or chat.status == "writing" or chat.human_takeover):
                chat.reminder_due_at = None
                return []
            if chat.reminder_sent:
                chat.reminder_due_at = None
                chat.draft = None
                _transition(db, chat, "ops")
                _event(db, chat, "handoff:no_reply")
                return []
            chat.reminder_sent = True
            if now is not None:
                chat.reminder_due_at = now + timedelta(seconds=self.settings.no_reply_handoff_seconds)
            return _reply(db, chat, "reminder")

    async def set_takeover(self, chat_id: int, enabled: bool | None) -> bool:
        async with write_transaction(self.engine, chat_id=chat_id) as db:
            chat = db.get(Conversation, chat_id)
            if chat is None:
                raise LookupError("Unknown conversation")
            target = not chat.human_takeover if enabled is None else enabled
            if target == chat.human_takeover:
                return target
            if chat.status in {"resolved", "abuse_closed"} or _suppression(db, chat.shipment_id):
                raise PermissionError("Conversation is closed")
            chat.human_takeover = target
            if target:
                chat.reminder_due_at = None
            if target and chat.status in {"collecting", "confirming"}:
                # A later 'yes' must not authorize a proposal made before the human took over.
                chat.draft = None
                _transition(db, chat, "open")
            elif not target and chat.status == "ops":
                _transition(db, chat, "open")
            db.add(TimelineEvent(shipment_id=chat.shipment_id, conversation_id=chat.id,
                                 event_type="HUMAN_TAKEOVER", human_takeover=target))
            return target

    async def manual_reply(self, chat_id: int, text: str) -> Message:
        async with write_transaction(self.engine, chat_id=chat_id) as db:
            chat = db.get(Conversation, chat_id)
            if chat is None:
                raise LookupError("Unknown conversation")
            if (not chat.human_takeover or chat.status in {"resolved", "abuse_closed"}
                    or _suppression(db, chat.shipment_id)):
                raise PermissionError("An active human takeover is required")
            message = Message(conversation_id=chat.id, role="ops", text=_mask(chat, text))
            db.add(message)
            _event(db, chat, "HUMAN_REPLY")
            db.flush()
            return message

    async def receive(self, chat_id: int, text: str, *, capture_handoff: bool = False) -> list[str]:
        async with write_transaction(self.engine, chat_id=chat_id) as db:
            chat = db.get(Conversation, chat_id)
            if chat is None:
                raise LookupError("Unknown conversation")
            shipment_id = chat.shipment_id
            chat.reminder_due_at = None
            stopped = _suppression(db, shipment_id)
            if stopped:
                if stopped.status == "opted_out":
                    db.add(_message(chat, "customer", _mask(chat, text), text, self.transcript_owner))
                    _event(db, chat, "CUSTOMER_MESSAGE")
                    return []
                if stopped.status != "stopping" or stopped.id != chat_id:
                    return []
            elif is_opt_out(text):
                db.add(_message(chat, "customer", _mask(chat, text), text, self.transcript_owner))
                _update_language(chat, rules.local_language(text))
                chat.draft = {"action": "opt_out"}
                _transition(db, chat, "stopping")
            elif chat.human_takeover or (capture_handoff and chat.status == "ops"):
                safe_text = _mask(chat, text)
                db.add(_message(chat, "customer", safe_text, text, self.transcript_owner))
                _event(db, chat, "CUSTOMER_MESSAGE")
                return []
            elif chat.status in rules.TERMINAL:
                return []
            elif chat.status != "writing":
                result = await self._turn(db, chat, text)
                if result is not None:
                    return result
            # Persist authorized payload before sending. An uncertain write must
            # retry the same NDR/action and payload, even after process restart.
        return await self.retry_pending_write(chat_id)

    async def _turn(self, db: Session, chat: Conversation, text: str) -> list[str] | None:
        draft = dict(chat.draft or {})
        previous = draft.get("action")
        brand = brand_policy(chat.shipment.brand)
        today = self.today()
        schedule = rules.local_schedule(text, today)
        schedule_only = bool(schedule) and rules.schedule_only(text)
        prior_language = chat.language
        _update_language(chat, rules.local_language(text, is_schedule=schedule_only))
        addr = rules.address_fields(text, draft.get("missing"))
        address_turn = (
            (rules.address_clue(text) and (not schedule or bool(rules.address_fields(text, None))))
            or (previous == "address" and bool(addr) and not schedule)
        )
        safe_text = "address [REDACTED]" if address_turn and addr else _mask(chat, text)
        db.add(_message(chat, "customer", safe_text, text, self.transcript_owner))

        edge = rules.edge_intent(text)
        conditional_return = edge == "policy" and rules.return_without_discount(text)
        if edge and not conditional_return:
            chat.draft = None
            _transition(db, chat, "abuse_closed" if edge == "abuse" else "open")
            return _reply(db, chat, edge)
        if previous is not None and brand is not None and not brand.allows(previous):
            return self._brand_handoff(db, chat)
        assent = rules.answer(text)
        requested_return = rules.return_instruction(text)
        if assent in rules.YES or (chat.status == "confirming" and previous == "rto" and requested_return):
            if chat.status != "confirming":
                return _reply(db, chat, draft.get("missing", "redirect"))
            if previous == "reattempt" and not rules.valid_schedule(
                    draft.get("date"), draft.get("slot"), self.today()):
                chat.draft = {"action": previous}
                _transition(db, chat, "collecting")
                return _reply(db, chat, "schedule")
            _transition(db, chat, "writing")
            return None
        if assent in rules.NO:
            chat.draft = None
            _transition(db, chat, "open")
            return _reply(db, chat, "redirect")

        if requested_return or conditional_return:
            action = "rto"
        elif address_turn:
            action = "address"
        elif schedule_only:
            action = "reattempt"
        else:
            try:
                if brand is None:
                    result = await self.extractor.extract(safe_text, prior_language, today, previous)
                else:
                    result = await self.extractor.extract(
                        safe_text, brand.language_for(prior_language), today, previous, brand=brand)
            except (ValueError, httpx.HTTPError, KeyError, TypeError):
                chat.draft = None
                _transition(db, chat, "ops")
                _event(db, chat, "handoff:extraction_failed")
                return _reply(db, chat, "ops")
            usage = result.usage
            chat.input_tokens += usage.prompt_tokens
            chat.output_tokens += usage.completion_tokens
            chat.estimated_cost_inr += (
                usage.prompt_tokens * Decimal(str(self.settings.input_inr_per_million))
                + usage.completion_tokens * Decimal(str(self.settings.output_inr_per_million))
            ) / 1_000_000
            _event(db, chat, "llm:extraction")
            if result.issue:
                _event(db, chat, f"llm:{result.issue}")
            if result.fields:
                _update_language(chat, result.fields.language)
            action = result.fields.intent if result.fields else "clarify"
            if action == "address_update":
                action = "address"
            if action == "reattempt":
                for key in ("date", "slot"):
                    value = getattr(result.fields, key)
                    if value is not None:
                        schedule.setdefault(key, value)

        if action not in ("reattempt", "address", "prepaid", "rto"):
            chat.draft = None
            _transition(db, chat, "abuse_closed" if action == "abuse" else "open")
            return _reply(db, chat, action if action in ("abuse", "policy") else "redirect")

        if brand is not None and not brand.allows(action):
            return self._brand_handoff(db, chat)
        return await self._propose(db, chat, action, schedule, addr, today)

    def _brand_handoff(self, db: Session, chat: Conversation) -> list[str]:
        chat.draft = None
        _transition(db, chat, "ops")
        _event(db, chat, "handoff:brand_policy")
        return _reply(db, chat, "ops")

    async def _propose(self, db: Session, chat: Conversation, action: str, schedule: dict,
                       addr: dict, today: date) -> list[str]:
        draft = dict(chat.draft or {})
        if action != draft.get("action"):
            draft = {"action": action}
        draft.pop("missing", None)
        missing = None
        if action == "reattempt":
            draft.update(schedule)
            if not rules.valid_schedule(draft.get("date"), draft.get("slot"), today):
                missing = "schedule"
        elif action == "address":
            if chat.city:
                draft.setdefault("city", chat.city)
            draft.update(addr)
            missing = rules.missing_address(draft)
            if not missing:
                try:
                    serviceable = await self.tms.check_pincode(draft["pincode"])
                except (httpx.HTTPError, ValueError):
                    _event(db, chat, "pincode:lookup_failed")
                    chat.draft = None
                    _transition(db, chat, "ops")
                    return _reply(db, chat, "ops")
                if not serviceable:
                    missing = "pincode"
                    del draft["pincode"]
        if missing:
            draft["missing"] = missing
        chat.draft = draft
        _transition(db, chat, "collecting" if missing else "confirming")
        if missing:
            return _reply(db, chat, missing)
        return _reply(db, chat, f"confirm_{action}", rules.summary(draft, chat.language),
                      owner=self.transcript_owner)

    async def retry_pending_write(self, chat_id: int) -> list[str]:
        async with write_transaction(self.engine, chat_id=chat_id) as db:
            chat = db.get(Conversation, chat_id)
            if chat is None:
                raise LookupError("Unknown conversation")
            if chat.status not in ("writing", "stopping"):
                return []
            if chat.status == "writing" and (chat.human_takeover or _suppression(db, chat.shipment_id)):
                return []
            draft = chat.draft
            action = draft["action"]
            args = (chat.shipment.awb, chat.ndr_id)
            _event(db, chat, f"write:{action}:attempt")
            try:
                if action == "address":
                    response = await self.tms.update_address(*args, **{key: draft[key] for key in (
                        "line1", "landmark", "city", "pincode")})
                elif action == "reattempt":
                    response = await self.tms.reattempt(*args, date=date.fromisoformat(draft["date"]),
                                                        slot=draft["slot"], note="")
                elif action == "prepaid":
                    response = await self.tms.prepaid(*args)
                elif action == "rto":
                    response = await self.tms.rto(*args, reason="customer_requested_return")
                elif action == "opt_out":
                    response = await self.tms.opt_out(*args)
                else:
                    raise RuntimeError("Unknown pending action")
            except (httpx.HTTPError, ValueError, TMSUnavailable) as exc:
                status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                _event(db, chat, f"write:{action}:failed", tms_http_status=status)
                if isinstance(exc, ValueError) and action in ("address", "reattempt"):
                    missing = "pincode" if action == "address" else "schedule"
                    chat.draft = {**draft, "missing": missing}
                    _transition(db, chat, "collecting")
                    return _reply(db, chat, missing)
                # Preserve the intent and failure event for a later retry.
                db.commit()
                raise PendingTMSWrite("TMS write pending retry") from None
            status_code = response.status_code if isinstance(response, httpx.Response) else None
            _event(db, chat, f"write:{action}:success", tms_http_status=status_code)
            chat.draft = None
            _transition(db, chat, "opted_out" if action == "opt_out" else "resolved")
            return _reply(db, chat, "stopped" if action == "opt_out" else "done")
