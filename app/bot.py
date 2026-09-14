"""
텔레그램 핸들러 모음. 들어오는 업데이트(메시지/명령어/첨부)를 받아 저장·LLM 처리·
응답까지 하고, build_bot_app()으로 python-telegram-bot Application을 조립한다.
"""
from datetime import datetime
from functools import wraps
from typing import Any, List, Optional

from telegram import Update
from telegram.error import Conflict, NetworkError, TimedOut
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters
)

from app.config import TELEGRAM_BOT_TOKEN, ALLOWED_TELEGRAM_USER_ID
from app.database import (
    init_db,
    save_chat_message,
    get_recent_chat_logs,
    get_today_facts,
    save_today_fact,
    add_reminder,
    cancel_reminder,
    get_pending_reminders,
    get_today_chat_logs
)
from app.llm_engine import process_user_message, generate_daily_note_markdown
from app.obsidian_writer import (
    is_valid_date_str,
    save_daily_note_if_not_downgrade,
    save_raw_chat_log,
)
from app.scheduler import init_scheduler, set_target_chat_id, get_target_chat_id
from app.telegram_utils import send_long_message
from app.logger import logger, notify_error

DATE_FORMAT = "%Y-%m-%d"
RECENT_HISTORY_LIMIT = 12


# ---------------------------------------------------------------------------
# 사용자에게 보내는 고정 문구
# ---------------------------------------------------------------------------

USER_FACING_ERROR = "⚠️ 죄송합니다, 요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요."

# 아래 두 문구는 Markdown으로 보내므로 명령어의 밑줄을 `\_`로 이스케이프한다.
# 텔레그램 legacy Markdown에서 `_`는 이탤릭 시작이라, `/cancel_reminder`가 그대로
# 들어가면 짝이 안 맞아 메시지 전체가 BadRequest로 거부된다 (2026-09-15 09:13:42
# "Help command error: can't find end of the entity starting at byte offset 536"
# — 그 536이 정확히 `/cancel` 뒤의 `_` 자리다). 평문으로 보내는 문구
# (UNKNOWN_COMMAND_TEXT 등)에는 이스케이프하면 백슬래시가 그대로 보이므로 쓰지 않는다.
WELCOME_TEXT = (
    "안녕하세요! 당신의 일상을 함께하고 기록하는 **능동형 개인 비서 봇**입니다. 😊\n\n"
    "• 평소처럼 편하게 대화하시면 됩니다.\n"
    "• 매일 자정, 수집된 일과가 **옵시디언 일기**로 자동 기록되어 텔레그램으로 전달됩니다.\n"
    "• 과거 일정(\"어제 XX 만남\", \"8월 10일에 제주도 갔다옴\")을 말씀하시면 과거 일기도 업데이트됩니다.\n\n"
    "명령어 목록:\n"
    "/summary - 오늘 현재까지 수집된 일과 요약 보기\n"
    "/make\\_daily\\_note - 지금 즉시 오늘 일기 옵시디언 생성 및 전송\n"
    "/reminders - 예약된 알림 목록 보기\n"
    "/cancel\\_reminder <번호> - 예약된 알림 취소\n"
    "/help - 도움말"
)

HELP_TEXT = (
    "💡 **비서 봇 사용 가이드**\n\n"
    "1. **일상 대화**: 출근, 식사, 약속, 기분 등을 자유롭게 공유해 주세요.\n"
    "2. **과거 소급 일기**: \"어제 OO 만났어\" 라고 말하면 과거 날짜의 일기도 자동 업데이트됩니다.\n"
    "3. **과거 검색**: \"지난번에 간 식당 어디였지?\" 하고 물어보시면 LLM Wiki와 과거 일기를 검색해 드립니다.\n"
    "4. **스마트 알림**: \"내일 3시에 미팅 알림해줘\" 라고 말해보세요. "
    "예약된 알림은 /reminders 로 확인하고 /cancel\\_reminder 로 취소합니다.\n\n"
    "※ 아직 글만 읽을 수 있습니다. 사진·음성에 캡션을 달아주시면 그 캡션은 기록됩니다."
)

UNKNOWN_COMMAND_TEXT = (
    "❓ 모르는 명령어입니다.\n\n"
    "/summary — 오늘 수집된 일과 요약\n"
    "/make_daily_note — 지금 즉시 오늘 일기 생성\n"
    "/reminders — 예약된 알림 목록\n"
    "/cancel_reminder <번호> — 예약된 알림 취소\n"
    "/help — 도움말\n\n"
    "명령어가 아니어도 그냥 편하게 말씀하시면 기록해 드립니다."
)

CANCEL_REMINDER_USAGE = "사용법: /cancel_reminder <번호>\n번호는 /reminders 로 확인하세요."


# ---------------------------------------------------------------------------
# 전송 헬퍼
# ---------------------------------------------------------------------------

async def reply_safely(message, text: str, parse_mode: Optional[str] = "Markdown"):
    """
    사용자에게 답장하는 유일한 통로. 그냥 reply_text(parse_mode="Markdown") 한 줄이던
    시절엔 세 가지로 죽을 수 있었다: (1) 4096자 길이 한도 초과, (2) LLM/사용자 텍스트에
    섞인 Markdown 특수문자로 인한 파싱 실패(BadRequest), (3) 일시적 네트워크 단절
    (NetworkError/TimedOut — PTB가 httpx.ConnectError 등을 감싸서 던진다). 셋 다 그 턴의
    봇 응답이 통째로 전달되지 않는 결과로 이어졌다 (2026-09-04 20:26 실사례: fact는
    저장됐지만 응답 전송만 실패).

    실제 청크 분할/재시도 로직은 telegram_utils.send_long_message에 있다 —
    scheduler.py의 자정 일기 전송도 같은 걸 쓰므로 여기는 Message.reply_text에 맞춘
    얇은 래퍼일 뿐이다.

    "유일한 통로"라고 적어놓고 정작 /start·/help·/summary·/make_daily_note의 안내
    문구 5곳이 reply_text를 직접 부르고 있었다. 그래서 2026-09-15 09:13:42 /help가
    Markdown 파싱 실패(BadRequest)로 평문 재전송 폴백을 타지 못하고 그대로 죽었다
    (사용자에겐 오류 안내만 갔다). 새 문구를 보낼 때도 reply_text를 직접 쓰지 말 것.
    """
    await send_long_message(
        lambda chunk, pm: message.reply_text(chunk, parse_mode=pm),
        text,
        parse_mode,
    )


async def apologize_safely(update: Update):
    """
    핸들러가 실패했을 때 사용자에게 "실패했다"는 사실만이라도 전한다.

    notify_error는 NOTIFY_ERRORS_TO_TELEGRAM이 꺼져 있으면(기본값, .env에 키조차
    없다) 로그만 남긴다. 그래서 그것만 믿으면 사용자는 메시지를 보내놓고 아무 응답도
    못 받은 채 왜인지도 모르게 된다 — 2026-09-04 20:26 "Handle message error:
    httpx.ConnectError"가 정확히 그랬다. 기술적 원문은 운영자용 스위치에 맡기고,
    여기서는 사람이 읽을 문장 하나만 보낸다.

    애초에 전송이 안 돼서 여기까지 온 경우(NetworkError 등)에는 이 사과도 실패한다.
    reply_safely가 이미 재시도를 하므로 그래도 안 되면 더 할 수 있는 게 없고, 여기서
    예외가 다시 튀면 guarded의 except 밖으로 새어나가버리므로 반드시 삼킨다.
    """
    message = getattr(update, "message", None)
    if message is None:
        return
    try:
        await reply_safely(message, USER_FACING_ERROR, parse_mode=None)
    except Exception as e:
        logger.warning(f"[오류 안내 전송 실패]: {e}")


# ---------------------------------------------------------------------------
# 핸들러 공통 껍데기
# ---------------------------------------------------------------------------

async def is_user_allowed(update: Update) -> bool:
    if not ALLOWED_TELEGRAM_USER_ID:
        return True
    user_id = str(update.effective_user.id)
    return user_id == str(ALLOWED_TELEGRAM_USER_ID)


def guarded(label: str):
    """
    모든 커맨드/메시지 핸들러가 "허용된 사용자인지 확인 -> 본문 실행 -> 실패하면
    운영자에게 로그 + 사용자에게 사과"라는 같은 껍데기를 그대로 복붙하고 있었다.
    그 껍데기를 여기로 뽑아서 각 핸들러엔 실제 로직만 남긴다 — 새 핸들러를 추가할 때
    인증 체크나 에러 처리를 깜빡할 여지도 없앤다. label은 기존 notify_error 메시지
    접두어(예: "Start command error")를 그대로 유지해 로그 grep 습관이 안 깨지게 했다.
    """
    def decorator(handler):
        @wraps(handler)
        async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
            try:
                if not await is_user_allowed(update):
                    return
                await handler(update, context)
            except Exception as e:
                chat = update.effective_chat
                await notify_error(context.application, chat.id if chat else None, f"{label}: {e}")
                await apologize_safely(update)
        return wrapper
    return decorator


# ---------------------------------------------------------------------------
# 명령어 핸들러
# ---------------------------------------------------------------------------

@guarded("Start command error")
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    set_target_chat_id(update.effective_chat.id)
    await reply_safely(update.message, WELCOME_TEXT)


@guarded("Help command error")
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reply_safely(update.message, HELP_TEXT)


@guarded("Summary command error")
async def summary_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    date_str = datetime.now().strftime(DATE_FORMAT)
    facts = get_today_facts(date_str)

    if not facts:
        await reply_safely(update.message, f"📝 **[{date_str}]** 아직 오늘 수집된 일과 정보가 없습니다.")
        return

    body = "\n".join(f"• {f}" for f in facts)
    await reply_safely(update.message, f"📝 **[{date_str}] 오늘 수집된 일과 정보**:\n\n{body}")


@guarded("Make daily note error")
async def make_daily_note_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    date_str = datetime.now().strftime(DATE_FORMAT)

    await reply_safely(update.message, "✍️ 오늘 일기를 옵시디언 문서로 합성 중입니다...", parse_mode=None)

    note = await generate_daily_note_markdown(
        date_str, get_today_facts(date_str), get_today_chat_logs(date_str)
    )
    file_path = save_daily_note_if_not_downgrade(date_str, note)

    if file_path is None:
        # 합성이 폴백으로 떨어졌는데 이미 일기가 있다. 두 번째 /make_daily_note에서
        # 503이 나면 첫 번째의 멀쩡한 결과를 지우게 되므로 저장하지 않는다.
        await reply_safely(
            update.message,
            f"⚠️ {date_str} 일기 합성에 실패해 기존 일기를 그대로 두었습니다.\n"
            "수집된 일과는 남아 있으니 잠시 후 다시 시도해 주세요.",
            parse_mode=None,
        )
        return

    # 예전엔 4000자 넘으면 뒷부분을 그냥 [:3900]+"..."로 잘라 버렸다 — reply_safely를
    # 쓰면 내용 손실 없이 여러 메시지로 나눠 보내고, 네트워크 재시도 보호도 같이 받는다.
    await reply_safely(
        update.message,
        f"✅ **일기 작성 완결 및 옵시디언 저장 완료!**\n저장 경로: `{file_path}`\n\n---\n{note.markdown}",
    )


@guarded("Reminders command error")
async def reminders_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    예약된 알림 목록. 예약만 되고 조회할 방법이 없어서, 한 달 전에 잡아둔 알림이
    있는지조차 확인할 수 없었다 (실제로 8/24에 잡힌 9/15 알림이 DB에만 남아 있었다).
    """
    pending = get_pending_reminders()
    if not pending:
        await reply_safely(update.message, "⏰ 예약된 알림이 없습니다.", parse_mode=None)
        return

    body = "\n".join(f"{r['id']}. {r['target_time']} — {r['content']}" for r in pending)
    await reply_safely(
        update.message,
        f"⏰ 예약된 알림 {len(pending)}건\n\n{body}\n\n취소: /cancel_reminder <번호>",
        parse_mode=None,
    )


@guarded("Cancel reminder command error")
async def cancel_reminder_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /cancel_reminder <번호>. 번호는 /reminders가 보여주는 것과 같은 DB의 id다.
    취소된 알림의 내용을 되짚어 보여준다 — 번호를 잘못 눌렀을 때 바로 알아채야 한다.
    """
    args = context.args if getattr(context, "args", None) else []
    if len(args) != 1 or not args[0].lstrip("-").isdigit():
        await reply_safely(update.message, CANCEL_REMINDER_USAGE, parse_mode=None)
        return

    cancelled = cancel_reminder(int(args[0]))
    if cancelled is None:
        await reply_safely(
            update.message,
            f"{args[0]}번 알림을 찾지 못했습니다. 이미 발송됐거나 취소된 번호일 수 있습니다.\n"
            "남아 있는 알림은 /reminders 로 확인하세요.",
            parse_mode=None,
        )
        return

    await reply_safely(
        update.message,
        f"🗑️ {cancelled['id']}번 알림을 취소했습니다.\n{cancelled['target_time']} — {cancelled['content']}",
        parse_mode=None,
    )


@guarded("Unknown command error")
async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    등록되지 않은 /명령어. 예전엔 어떤 핸들러도 매칭되지 않아 조용히 무시됐고,
    오타 하나에 봇이 먹통이 된 것처럼 보였다. 반드시 모든 CommandHandler 뒤에
    등록해야 한다 (PTB는 같은 group 안에서 처음 매칭된 핸들러 하나만 실행한다).
    """
    await reply_safely(update.message, UNKNOWN_COMMAND_TEXT, parse_mode=None)


# ---------------------------------------------------------------------------
# 메시지 처리
# ---------------------------------------------------------------------------

def _record_message(date_str: str, sender: str, text: str) -> None:
    """대화 한 줄을 두 군데에 남긴다: DB(chat_logs)와 볼트의 raw/YYYY-MM-DD.md.
    raw/는 별도 LLM Wiki 프로젝트의 compile 입력이라 append만 하고 절대 고쳐 쓰지 않는다."""
    save_chat_message(sender, text)
    save_raw_chat_log(date_str, sender, text)


def _resolve_target_date(raw_target_date: Any, today_date_str: str) -> str:
    """
    LLM이 고른 기록 대상 날짜. "어제 XX 했어"처럼 과거를 말하면 그 날짜가 온다.
    형식이 보장되지 않는 값이라(파일 경로로 쓰인다) 검증하고, 이상하면 오늘로 돌린다.
    """
    if is_valid_date_str(raw_target_date):
        return raw_target_date
    logger.warning(
        f"[target_date invalid] LLM이 잘못된 형식의 target_date를 반환함: {raw_target_date!r} — 오늘 날짜로 대체"
    )
    return today_date_str


def _save_new_facts(date_str: str, extracted_facts: List[str], known_facts: List[str]) -> int:
    """
    아직 저장되지 않은 fact만 저장하고, 새로 저장한 개수를 돌려준다.

    known_facts는 복사해서 쓴다 — 원본을 그대로 참조하면 호출자가 넘긴 리스트까지
    같이 바뀐다. 저장할 때마다 사본에 더해두므로, 같은 턴 안에서 겹치는 fact가 또
    나와도 중복 저장되지 않는다.
    """
    known = list(known_facts)
    saved = 0
    for fact in extracted_facts:
        if not fact or fact in known:
            continue
        save_today_fact(date_str, fact)
        known.append(fact)
        saved += 1
        logger.info(f"[Fact Extracted for {date_str}]: {fact}")
    return saved


async def _regenerate_past_note(date_str: str) -> str:
    """
    과거 날짜에 fact가 추가됐을 때 그 날 일기를 다시 합성해 덮어쓴다.
    사용자에게 덧붙일 안내 문구를 돌려준다.

    폴백 본문으로 기존 과거 일기를 덮어쓰지 않는다. 2026-08-24 20:30에 정확히 이
    경로가 429 3연속 실패 후 폴백으로 2026-08-23.md(정상 합성본 1,999자)를 455자
    fact 나열로 덮어썼고, 20일 넘게 그 상태로 남아 위키까지 그걸 ingest했다.
    """
    note = await generate_daily_note_markdown(
        date_str, get_today_facts(date_str), get_today_chat_logs(date_str)
    )
    if save_daily_note_if_not_downgrade(date_str, note) is None:
        return (
            f"\n\n📅 **[{date_str}]** 말씀하신 내용은 기록했지만, 일기 본문 재생성에 "
            "실패해 기존 일기는 그대로 두었습니다. 나중에 다시 만들면 반영됩니다."
        )
    return f"\n\n📅 **[{date_str} 과거 일기 업데이트]** 수집된 내용이 해당 날짜 일기에 소급 반영되었습니다."


def _schedule_reminder(reminder_intent: Any) -> str:
    """
    LLM이 알림 의도를 잡아냈으면 예약하고, 사용자에게 덧붙일 안내 문구를 돌려준다.
    예약할 게 없으면 빈 문자열.

    예전엔 LLM이 준 시각을 그대로 저장했다. get_due_reminders가 시각을 문자열로
    비교하므로 "내일 15시" 같은 값은 어떤 날짜보다도 큰 값이 되어 영원히 울리지
    않았다 — "예약되었습니다"라고 답해놓고서. 이제 add_reminder가 거부하고, 그
    사실을 사용자에게 그대로 전한다.
    """
    if not isinstance(reminder_intent, dict):
        return ""

    target_time = reminder_intent.get("target_time")
    content = reminder_intent.get("content")
    if not target_time or not content:
        return ""

    try:
        reminder_id = add_reminder(target_time, content)
    except ValueError as e:
        logger.warning(f"[reminder_intent invalid] 알림 예약 실패: {e}")
        return (
            f"\n\n⚠️ '{content}' 알림은 시각({target_time})을 이해하지 못해 예약하지 못했습니다. "
            "\"2026-09-15 09:00\"처럼 날짜와 시각을 알려주세요."
        )

    return (
        f"\n\n⏰ `{target_time}`에 '{content}' 알림이 예약되었습니다. "
        f"(취소: /cancel_reminder {reminder_id})"
    )


async def process_text_message(update: Update, user_text: str):
    """
    "사용자가 글로 뭔가 말했다"를 처리하는 본체. handle_message에서 분리한 이유는
    사진/음성에 달린 캡션도 똑같이 이 경로를 타야 하기 때문이다 — 캡션은 사용자가
    직접 쓴 문장이라 일반 메시지와 다르게 취급할 이유가 없고, 예전엔 첨부가 달렸다는
    이유만으로 핸들러 자체가 없어 통째로 사라졌다.
    """
    set_target_chat_id(update.effective_chat.id)
    today_date_str = datetime.now().strftime(DATE_FORMAT)

    # 1. 사용자 발언을 먼저 그대로 남긴다 (LLM 처리 성패와 무관하게 원문은 보존)
    _record_message(today_date_str, "user", user_text)

    # 2. LLM에 넘길 맥락을 모아 처리
    today_facts = get_today_facts(today_date_str)
    result = await process_user_message(
        user_text,
        get_recent_chat_logs(limit=RECENT_HISTORY_LIMIT),
        today_facts,
        today_date_str,
    )
    bot_response = result.get("response_text", "감사합니다. 기록해 드릴게요!")
    target_date = _resolve_target_date(result.get("target_date", today_date_str), today_date_str)

    # 3. 추출된 fact를 target_date에 저장 (오늘이 아닐 수 있다 — 소급 기록)
    is_past = target_date != today_date_str
    known_facts = get_today_facts(target_date) if is_past else today_facts
    saved_count = _save_new_facts(target_date, result.get("extracted_facts", []), known_facts)

    # 4. 과거 날짜에 새 내용이 붙었으면 그 날 일기를 다시 만든다
    if is_past and saved_count:
        bot_response += await _regenerate_past_note(target_date)

    # 5. 알림 예약
    bot_response += _schedule_reminder(result.get("reminder_intent"))

    # 6. 봇 응답도 기록하고 전송
    _record_message(today_date_str, "bot", bot_response)
    await reply_safely(update.message, bot_response)


@guarded("Handle message error")
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await process_text_message(update, update.message.text)


# 텔레그램 Message 객체에서 첨부 종류를 알아내기 위한 (속성, 한국어 이름) 목록.
# 순서가 중요하다: video_note/voice는 각각 video/audio 속성과 같이 오지 않지만,
# 위에서부터 처음 매칭되는 것을 쓰므로 더 구체적인 것을 앞에 둔다.
_ATTACHMENT_LABELS = (
    ("voice", "음성 메시지"),
    ("video_note", "영상 메시지"),
    ("audio", "오디오 파일"),
    ("photo", "사진"),
    ("video", "영상"),
    ("animation", "GIF"),
    ("sticker", "스티커"),
    ("document", "파일"),
    ("location", "위치"),
    ("contact", "연락처"),
    ("poll", "투표"),
)


def describe_attachment(message) -> str:
    for attr, label in _ATTACHMENT_LABELS:
        if getattr(message, attr, None):
            return label
    return "이 형식의 메시지"


@guarded("Handle non-text message error")
async def handle_non_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    사진/음성/스티커/파일 등 텍스트가 아닌 메시지. 예전엔 핸들러가
    `filters.TEXT & ~filters.COMMAND` 하나뿐이라 이런 메시지는 저장도 응답도 없이
    그냥 사라졌다 — 사용자 입장에선 봇이 죽은 것과 구분이 안 된다.

    캡션이 달려 있으면 그 캡션은 사용자가 직접 쓴 문장이므로 일반 메시지와 똑같이
    처리한다 (사진 + "오늘 점심" 캡션이 통째로 버려지던 게 제일 아까웠다). 캡션은
    그대로 넘긴다 — "[사진]" 같은 꼬리표를 붙이면 그게 raw/를 거쳐 위키에 그대로
    적힌다.

    캡션이 없으면 아무것도 기록하지 않고 못 읽는다는 사실만 알린다. "사진 1장 받음"
    같은 자리표시자를 raw/에 남기면 위키 compile이 그걸 그날의 일과로 적어 넣는데,
    내용이 없는 기록은 일기에 도움이 안 된다.
    """
    message = update.message
    if message is None:
        return

    set_target_chat_id(update.effective_chat.id)

    caption = (message.caption or "").strip()
    if caption:
        await process_text_message(update, caption)
        return

    await reply_safely(
        message,
        f"⚠️ 아직 {describe_attachment(message)}는 읽지 못합니다. "
        "기록하고 싶은 내용을 글로 적어주시면 담아둘게요.",
        parse_mode=None,
    )


# ---------------------------------------------------------------------------
# 앱 조립
# ---------------------------------------------------------------------------

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    """
    개별 핸들러/job을 빠져나온 예외를 받는다 (폴링 루프 자체에서 난 에러처럼
    핸들러의 try/except가 닿을 수 없는 것들). 폴링 중의 일시적 네트워크 문제는
    python-telegram-bot이 알아서 재시도하므로 조용히 로그만 남긴다.
    """
    error = context.error
    if isinstance(error, (NetworkError, TimedOut)):
        logger.warning(f"[Network hiccup during polling, PTB will auto-retry]: {error}")
        return

    if isinstance(error, Conflict):
        # 텔레그램 서버가 이전 getUpdates 연결을 아직 붙들고 있을 때 나는 에러.
        # 로그상 2026-08-27 ~ 09-12에 5번 났는데 매번 봇은 그대로 살아서 이후
        # 메시지를 정상 처리했다(예: 09-12 08:00 Conflict -> 10:54 fact 추출).
        # 사용자가 할 수 있는 일도, 봇이 해야 할 일도 없으므로 알리지 않는다.
        logger.warning(f"[Conflict during polling, PTB will resume]: {error}")
        return

    logger.error("Unhandled exception", exc_info=error)
    chat_id = update.effective_chat.id if isinstance(update, Update) and update.effective_chat else get_target_chat_id()
    if chat_id:
        await notify_error(context.application, chat_id, f"Unhandled error: {error}")


async def post_init(app: Application):
    init_scheduler(app)


def build_bot_app() -> Application:
    init_db()

    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("summary", summary_command))
    app.add_handler(CommandHandler("make_daily_note", make_daily_note_command))
    app.add_handler(CommandHandler("reminders", reminders_command))
    app.add_handler(CommandHandler("cancel_reminder", cancel_reminder_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    # 위 CommandHandler들 다음에 와야 한다 — 같은 group에서는 처음 매칭된 핸들러만
    # 실행되므로, 이게 앞에 있으면 /help까지 "모르는 명령어"가 되어버린다.
    app.add_handler(MessageHandler(filters.COMMAND, unknown_command))
    # 남은 전부(사진/음성/스티커/파일...). StatusUpdate(입장/퇴장 알림 등)는 사용자가
    # 보낸 메시지가 아니므로 제외한다.
    app.add_handler(MessageHandler(
        ~filters.COMMAND & ~filters.TEXT & ~filters.StatusUpdate.ALL,
        handle_non_text_message,
    ))
    app.add_error_handler(global_error_handler)

    return app
