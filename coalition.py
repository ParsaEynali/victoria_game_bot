# -*- coding: utf-8 -*-
"""Coalition campaigns — several lords, one campaign.

A plain campaign is an announcement: one lord fills the form, the war channel
hears about it, nothing is bound to it. A coalition campaign is a thing with
members: the starting lord invites other lords, every participant commits real
troops that are escrowed until the campaign is resolved, and the announcement
names every commander.

The shape of the feature follows the paths the codebase already trusts:

    invites        treaty-style: an inline message with Join / Decline in the
                   invited lord's own group, refused once stale.
    escrow         trade-style: committed units are deducted the moment they
                   are pledged and returned on resolution, all in one
                   transaction, so a restart loses nothing.
    locks          a country inside a coalition can join no other, and ships or
                   caravans cannot be pledged while the matching trade kind is
                   in flight — the guard is injected by main*.py, exactly like
                   admin_panel receives active_trade_groups.

There is no battle simulation here. Resolving a campaign is an admin act: a
survival percentage per participant, applied in one transaction. What returns
is credited back; the rest was lost.

main*.py routes 'cc:' callbacks here (behind the 'coalition' feature toggle)
and admin_panel routes 'ap:col…' callbacks here.
"""

import html
import json
import re
import threading
import time

from telebot import types

import asset_catalog as catalog

PREFIX = 'cc:'

# Ops the admin panel dispatches to this module, plus the ones main*.py routes
# directly by prefix. The panel ops all start with 'col'.
OPS = frozenset({'col', 'colv', 'colr', 'colc', 'colcc', 'cols', 'colsm', 'colsd'})

# Which pledged unit kinds a trade in flight blocks. A convoy locks its own
# vehicles, so a country with a sea trade sailing cannot pledge ships, and a
# land trade in flight blocks caravans.
SHIP_KEYS = frozenset({'small_ships', 'medium_ships', 'large_ships'})
CARAVAN_KEYS = frozenset({'caravans'})

DEFAULT_MAX_ALLIES = 2
DEFAULT_INVITE_DAYS = 7
MAX_ALLIES_LIMIT = 5

COL_KEY = 'coalition_max_allies'
DAYS_KEY = 'coalition_invite_days'

_KEY_RE = re.compile(r'^[a-z][a-z0-9_]{1,30}$')

STRINGS = {
    'fa': {
        'err_generic': "خطایی رخ داد. دوباره تلاش کنید.",
        'not_lord': "شما لرد کشوری نیستید.",
        'not_registered': "این گروه هنوز کشوری ندارد.",
        'already_member': "این کشور از قبل در یک لشکرکشی مشترک است.",
        'kind_prompt': "🤝 لشکرکشی مشترک — نوع لشکرکشی را انتخاب کنید:",
        'at_land': "زمینی",
        'at_sea': "دریایی",
        'details_prompt': "اطلاعات ارتش مشترک را وارد کنید:",
        'origin_prompt': "مبدأ لشکرکشی را وارد کنید:",
        'destination_prompt': "مقصد لشکرکشی را وارد کنید:",
        'arrival_prompt': "زمان رسیدن را وارد کنید:",
        'empty_answer': "چیزی وارد نشد. دوباره تلاش کنید.",
        'no_units_owned': "کشور شما نیرویی برای فرستادن ندارد.",
        'commit_prompt': "چند {name} می‌فرستید؟ (حداکثر {n}؛ ۰ = هیچ)",
        'bad_amount': "یک عدد بین ۰ و {n} وارد کنید.",
        'draft_preview': "⚔️ <b>پیش‌نمایش لشکرکشی مشترک</b>\nنوع: {kind}\n"
                         "مقصد: {dest}\n⌛️ زمان رسیدن: {when}\n\nنیروهای شما:",
        'btn_confirm': "✅ تأیید و فرستادن دعوت‌ها",
        'btn_cancel': "🚫 لغو",
        'expired_draft': "این لشکرکشی دیگر در جریان نیست. از اول شروع کنید.",
        'trade_block_sea': "🚢 تا وقتی تجارت دریایی در جریان است، نمی‌توانید کشتی بفرستید.",
        'trade_block_land': "🐫 تا وقتی تجارت زمینی در جریان است، نمی‌توانید کاروان بفرستید.",
        'pledge_failed': "ثبت نیروها ممکن نشد؛ شمار دیگری همین حالا تغییرشان داده است.",
        'opened': "✅ لشکرکشی مشترک ساخته شد. حالا هم‌پیمان‌ها را انتخاب کنید.",
        'draft_cancelled': "🚫 لشکرکشی مشترک لغو شد؛ چیزی ثبت نشد.",
        'campaign_gone': "این لشکرکشی دیگر در جریان نیست.",
        'not_leader': "فقط فرمانده لشکرکشی می‌تواند این کار را بکند.",
        'pick_allies': "🤝 هم‌پیمان‌ها (حداکثر {cap}؛ {left} جا باقی مانده):",
        'btn_board': "📋 وضعیت لشکرکشی",
        'already_invited': "این کشور از قبل دعوت شده است.",
        'cap_full': "ظرفیت هم‌پیمان‌ها پر است.",
        'target_busy': "این کشور از قبل در لشکرکشی مشترک دیگری است.",
        'invite_sent': "✅ دعوت فرستاده شد.",
        'invite_msg': "🤝 <b>دعوت به لشکرکشی مشترک</b>\n{leader} کشور شما را به یک "
                      "لشکرکشی {kind} به مقصد {dest} دعوت می‌کند.\n⌛️ زمان رسیدن: {when}"
                      "\n\nشرکت می‌کنید؟",
        'btn_join': "✅ شرکت می‌کنم",
        'btn_decline': "❌ نه",
        'no_invite': "شما دعوت فعالی ندارید.",
        'invite_expired': "این دعوت منقضی شده است.",
        'join_ask': "حالا نیروهایی را که می‌فرستید مشخص کنید:",
        'no_units_committed': "هیچ نیرویی مشخص نشد؛ دعوت پذیرفته نشد.",
        'joined': "✅ نیروهای شما ثبت شد. تا پایان لشکرکشی در دسترس نیستند.",
        'ally_joined': "🤝 {country} به لشکرکشی مشترک پیوست.",
        'declined': "دعوت رد شد.",
        'ally_declined': "❌ {country} دعوت را رد کرد.",
        'btn_invite': "🤝 دعوت از هم‌پیمان",
        'btn_launch': "⚔️ حرکت!",
        'role_leader': "فرمانده",
        'role_ally': "هم‌پیمان",
        'm_invited': " (در انتظار پاسخ)",
        'member_line': "🏳 {country} — {role}{state}\n{units}",
        'board': "⚔️ <b>لشکرکشی مشترک #{cid}</b>\nنوع: {kind} | مقصد: {dest} | "
                 "⌛️ {when}\nوضعیت: {status}\n\n{members}",
        'st_open': "در انتظار حرکت",
        'st_launched': "در میدان",
        'st_resolved': "پایان‌یافته",
        'st_cancelled': "لغو‌شده",
        'launched_member': "⚔️ لشکرکشی مشترک به مقصد {dest} آغاز شد. نیروهای شما در "
                           "میدان‌اند.",
        'war_headline': "⚔️ ارتش‌های {countries} به مقصد {dest} حرکت کردند ({kind})"
                        "\n⌛️ زمان رسیدن: {when}",
        'details_line': "📝 جزئیات: {details}",
        'report_member': "🏳 {country}:\n{units}",
        'launched': "✅ لشکرکشی آغاز شد و به کانال جنگ اعلام گردید.",
        'cannot_cancel': "بعد از آغاز حرکت، لشکرکشی فقط از پنل مدیریت پایان می‌یابد.",
        'cancelled': "🚫 لشکرکشی مشترک لغو شد و همه نیروها برگشتند.",
        'cancel_notice': "🚫 لشکرکشی مشترک لغو شد؛ نیروهای شما برگشتند.",
        'unit_line': "• {name}: {n}",
        'no_units': "نیرویی ثبت نشده.",
        'col_title': "⚔️ <b>لشکرکشی‌های مشترک</b>\n{rows}",
        'col_none': "در حال حاضر لشکرکشی مشترکی در جریان نیست.",
        'col_row': "• #{cid} — {kind} → {dest} ({status})",
        'col_button': "#{cid} → {dest}",
        'btn_settings': "⚙️ تنظیمات",
        'btn_resolve': "🏁 پایان و بازگرداندن نیروها",
        'btn_back_list': "🔙 بازگشت به فهرست",
        'owner_only_cancel': "لغو لشکرکشیِ آغازشده فقط توسط مالک ربات ممکن است.",
        'resolve_prompt': "چند درصد از نیروهای {country} برگشتند؟\n{units}\n"
                          "(عدد بین ۰ تا ۱۰۰)",
        'bad_pct': "یک عدد بین ۰ تا ۱۰۰ وارد کنید.",
        'resolved_member': "🏁 لشکرکشی به مقصد {dest} پایان یافت؛ {pct}٪ از نیروهای شما "
                           "برگشتند.",
        'cancel_confirm': "لشکرکشی لغو شود و همه نیروها برگردند؟",
        'btn_cancel_yes': "🚫 بله، لغو کن",
        'settings_title': "⚙️ تنظیمات لشکرکشی مشترک",
        'set_max': "🤝 حداکثر هم‌پیمان‌ها: {n}",
        'set_days': "⏳ مهلت پاسخ دعوت (روز): {n}",
        'ask_max': "حداکثر تعداد هم‌پیمان‌ها را وارد کنید (۰ تا {n}):",
        'ask_days': "مهلت پاسخ دعوت را وارد کنید (۱ تا ۳۶۵ روز):",
        'bad_setting': "عدد واردشده در محدوده مجاز نیست.",
        'setting_saved': "✅ ذخیره شد.",
    },
    'en': {
        'err_generic': "Something went wrong. Please try again.",
        'not_lord': "You are not the lord of any country.",
        'not_registered': "This group has no country yet.",
        'already_member': "This country is already on a coalition campaign.",
        'kind_prompt': "🤝 Joint campaign — choose the type:",
        'at_land': "Land",
        'at_sea': "Sea",
        'details_prompt': "Enter the coalition army information:",
        'origin_prompt': "Enter the origin of the campaign:",
        'destination_prompt': "Enter the destination of the campaign:",
        'arrival_prompt': "Enter the arrival time:",
        'empty_answer': "Nothing was entered. Please try again.",
        'no_units_owned': "Your country has no troops to send.",
        'commit_prompt': "How many {name} will you send? (up to {n}; 0 = none)",
        'bad_amount': "Enter a whole number between 0 and {n}.",
        'draft_preview': "⚔️ <b>Joint campaign preview</b>\nType: {kind}\n"
                         "Destination: {dest}\n⌛️ Arrival: {when}\n\nYour troops:",
        'btn_confirm': "✅ Confirm and send invites",
        'btn_cancel': "🚫 Cancel",
        'expired_draft': "That campaign is no longer in progress. Please start again.",
        'trade_block_sea': "🚢 You cannot pledge ships while a sea trade is in flight.",
        'trade_block_land': "🐫 You cannot pledge caravans while a land trade is in flight.",
        'pledge_failed': "The troops could not be pledged; somebody changed them just now.",
        'opened': "✅ The coalition campaign is created. Now pick your allies.",
        'draft_cancelled': "🚫 Joint campaign cancelled; nothing was pledged.",
        'campaign_gone': "That campaign is no longer in progress.",
        'not_leader': "Only the campaign's commander can do that.",
        'pick_allies': "🤝 Allies (up to {cap}; {left} seats left):",
        'btn_board': "📋 Campaign status",
        'already_invited': "That country is already invited.",
        'cap_full': "The coalition is full.",
        'target_busy': "That country is already on another coalition campaign.",
        'invite_sent': "✅ The invite has been sent.",
        'invite_msg': "🤝 <b>Coalition campaign invite</b>\n{leader} invites your country "
                      "on a {kind} campaign against {dest}.\n⌛️ Arrival: {when}\n\n"
                      "Will you join?",
        'btn_join': "✅ I will join",
        'btn_decline': "❌ No",
        'no_invite': "You have no open invite.",
        'invite_expired': "That invite has expired.",
        'join_ask': "Now choose the troops you will send:",
        'no_units_committed': "No troops were chosen; the invite was not accepted.",
        'joined': "✅ Your troops are pledged. They are locked until the campaign ends.",
        'ally_joined': "🤝 {country} has joined the coalition campaign.",
        'declined': "Invite declined.",
        'ally_declined': "❌ {country} declined the invite.",
        'btn_invite': "🤝 Invite an ally",
        'btn_launch': "⚔️ March!",
        'role_leader': "commander",
        'role_ally': "ally",
        'm_invited': " (awaiting reply)",
        'member_line': "🏳 {country} — {role}{state}\n{units}",
        'board': "⚔️ <b>Coalition campaign #{cid}</b>\nType: {kind} | Destination: {dest}"
                 " | ⌛️ {when}\nStatus: {status}\n\n{members}",
        'st_open': "forming",
        'st_launched': "in the field",
        'st_resolved': "resolved",
        'st_cancelled': "cancelled",
        'launched_member': "⚔️ The joint campaign against {dest} has set out. Your troops "
                           "are in the field.",
        'war_headline': "⚔️ The armies of {countries} have set out for {dest} ({kind})"
                        "\n⌛️ Arrival time: {when}",
        'details_line': "📝 Details: {details}",
        'report_member': "🏳 {country}:\n{units}",
        'launched': "✅ The campaign has launched and was announced on the war channel.",
        'cannot_cancel': "After the march begins, only the admin panel can end the campaign.",
        'cancelled': "🚫 The coalition campaign was cancelled and every troop returned.",
        'cancel_notice': "🚫 The coalition campaign was cancelled; your troops returned.",
        'unit_line': "• {name}: {n}",
        'no_units': "No troops pledged.",
        'col_title': "⚔️ <b>Coalition campaigns</b>\n{rows}",
        'col_none': "No coalition campaign is in progress.",
        'col_row': "• #{cid} — {kind} → {dest} ({status})",
        'col_button': "#{cid} → {dest}",
        'btn_settings': "⚙️ Settings",
        'btn_resolve': "🏁 End it and return the troops",
        'btn_back_list': "🔙 Back to the list",
        'owner_only_cancel': "Cancelling a launched campaign is the bot owner's alone.",
        'resolve_prompt': "What percentage of {country}'s troops returned?\n{units}\n"
                          "(a number from 0 to 100)",
        'bad_pct': "Enter a number between 0 and 100.",
        'resolved_member': "🏁 The campaign against {dest} is over; {pct}% of your troops "
                           "returned.",
        'cancel_confirm': "Cancel the campaign and return every troop?",
        'btn_cancel_yes': "🚫 Yes, cancel it",
        'settings_title': "⚙️ Coalition campaign settings",
        'set_max': "🤝 Max allies: {n}",
        'set_days': "⏳ Invite expiry (days): {n}",
        'ask_max': "Enter the maximum number of allies (0 to {n}):",
        'ask_days': "Enter the invite expiry (1 to 365 days):",
        'bad_setting': "That number is out of range.",
        'setting_saved': "✅ Saved.",
    },
    'tr': {
        'err_generic': "Bir hata oluştu. Lütfen tekrar deneyin.",
        'not_lord': "Hiçbir ülkenin lordu değilsiniz.",
        'not_registered': "Bu grubun henüz bir ülkesi yok.",
        'already_member': "Bu ülke zaten bir ittifak seferinde.",
        'kind_prompt': "🤝 İttifak seferi — türü seçin:",
        'at_land': "Kara",
        'at_sea': "Deniz",
        'details_prompt': "İttifak ordusu bilgilerini girin:",
        'origin_prompt': "Seferin çıkış yerini girin:",
        'destination_prompt': "Seferin hedefini girin:",
        'arrival_prompt': "Varış zamanını girin:",
        'empty_answer': "Hiçbir şey girilmedi. Lütfen tekrar deneyin.",
        'no_units_owned': "Ülkenizin gönderecek askeri yok.",
        'commit_prompt': "Kaç {name} göndereceksiniz? (en fazla {n}; 0 = hiç)",
        'bad_amount': "0 ile {n} arasında bir sayı girin.",
        'draft_preview': "⚔️ <b>İttifak seferi önizlemesi</b>\nTür: {kind}\n"
                         "Hedef: {dest}\n⌛️ Varış: {when}\n\nBirlikleriniz:",
        'btn_confirm': "✅ Onayla ve davetleri gönder",
        'btn_cancel': "🚫 İptal",
        'expired_draft': "O sefer artık sürmüyor. Lütfen yeniden başlayın.",
        'trade_block_sea': "🚢 Deniz ticareti sürerken gemi taahhüt edemezsiniz.",
        'trade_block_land': "🐫 Kara ticareti sürerken kervan taahhüt edemezsiniz.",
        'pledge_failed': "Birlikler taahhüt edilemedi; birileri onları az önce değiştirdi.",
        'opened': "✅ İttifak seferi oluşturuldu. Şimdi müttefiklerinizi seçin.",
        'draft_cancelled': "🚫 İttifak seferi iptal edildi; hiçbir şey taahhüt edilmedi.",
        'campaign_gone': "O sefer artık sürmüyor.",
        'not_leader': "Bunu yalnızca seferin komutanı yapabilir.",
        'pick_allies': "🤝 Müttefikler (en fazla {cap}; {left} yer kaldı):",
        'btn_board': "📋 Sefer durumu",
        'already_invited': "O ülke zaten davet edildi.",
        'cap_full': "İttifak dolu.",
        'target_busy': "O ülke zaten başka bir ittifak seferinde.",
        'invite_sent': "✅ Davet gönderildi.",
        'invite_msg': "🤝 <b>İttifak seferi daveti</b>\n{leader}, ülkenizi {dest} hedefine "
                      "{kind} seferine davet ediyor.\n⌛️ Varış: {when}\n\nKatılır mısınız?",
        'btn_join': "✅ Katılacağım",
        'btn_decline': "❌ Hayır",
        'no_invite': "Açık bir davetiniz yok.",
        'invite_expired': "Bu davetin süresi doldu.",
        'join_ask': "Şimdi göndereceğiniz birlikleri seçin:",
        'no_units_committed': "Hiçbir birlik seçilmedi; davet kabul edilmedi.",
        'joined': "✅ Birlikleriniz taahhüt edildi. Sefer bitene kadar kilitli kalacaklar.",
        'ally_joined': "🤝 {country} ittifak seferine katıldı.",
        'declined': "Davet reddedildi.",
        'ally_declined': "❌ {country} daveti reddetti.",
        'btn_invite': "🤝 Müttefik davet et",
        'btn_launch': "⚔️ Yürüyüş!",
        'role_leader': "komutan",
        'role_ally': "müttefik",
        'm_invited': " (yanıt bekleniyor)",
        'member_line': "🏳 {country} — {role}{state}\n{units}",
        'board': "⚔️ <b>İttifak seferi #{cid}</b>\nTür: {kind} | Hedef: {dest} | "
                 "⌛️ {when}\nDurum: {status}\n\n{members}",
        'st_open': "oluşuyor",
        'st_launched': "sahada",
        'st_resolved': "sonuçlandı",
        'st_cancelled': "iptal edildi",
        'launched_member': "⚔️ {dest} hedefine ortak sefer başladı. Birlikleriniz sahada.",
        'war_headline': "⚔️ {countries} orduları {dest} hedefine harekete geçti ({kind})"
                        "\n⌛️ Varış zamanı: {when}",
        'details_line': "📝 Detaylar: {details}",
        'report_member': "🏳 {country}:\n{units}",
        'launched': "✅ Sefer başladı ve savaş kanalında duyuruldu.",
        'cannot_cancel': "Yürüyüş başladıktan sonra seferi yalnızca yönetim paneli bitirebilir.",
        'cancelled': "🚫 İttifak seferi iptal edildi ve tüm birlikler geri döndü.",
        'cancel_notice': "🚫 İttifak seferi iptal edildi; birlikleriniz geri döndü.",
        'unit_line': "• {name}: {n}",
        'no_units': "Birlik taahhüt edilmedi.",
        'col_title': "⚔️ <b>İttifak seferleri</b>\n{rows}",
        'col_none': "Şu anda sürmekte olan bir ittifak seferi yok.",
        'col_row': "• #{cid} — {kind} → {dest} ({status})",
        'col_button': "#{cid} → {dest}",
        'btn_settings': "⚙️ Ayarlar",
        'btn_resolve': "🏁 Bitir ve birlikleri geri getir",
        'btn_back_list': "🔙 Listeye dön",
        'owner_only_cancel': "Başlatılmış bir seferi iptal etmek yalnızca bot sahibine aittir.",
        'resolve_prompt': "{country} birliklerinin yüzde kaçı döndü?\n{units}\n"
                          "(0 ile 100 arasında bir sayı)",
        'bad_pct': "0 ile 100 arasında bir sayı girin.",
        'resolved_member': "🏁 {dest} hedefine sefer sona erdi; birliklerinizin %{pct}'i "
                           "geri döndü.",
        'cancel_confirm': "Sefer iptal edilip tüm birlikler geri getirilsin mi?",
        'btn_cancel_yes': "🚫 Evet, iptal et",
        'settings_title': "⚙️ İttifak seferi ayarları",
        'set_max': "🤝 En fazla müttefik: {n}",
        'set_days': "⏳ Davet süresi (gün): {n}",
        'ask_max': "En fazla müttefik sayısını girin (0 ile {n} arası):",
        'ask_days': "Davet süresini girin (1 ile 365 gün arası):",
        'bad_setting': "Girilen sayı aralıkta değil.",
        'setting_saved': "✅ Kaydedildi.",
    },
}

_bot = None
_conn = None
_CHANNEL = None
_WAR_CHANNEL = None
_lang = 'fa'
_is_admin = None
_is_owner = None
_require_admin = None
_answer = None
_show = None
_log = None
_next_step = None
_back_button = None
_title = None
_notify_admins = None
_war_photo = None
_vehicle_guard = None      # (group_id, kind) -> trade of that kind is in flight
_lock = threading.RLock()

# Drafts while a leader or a joining lord is still answering questions, keyed
# by user id. In memory only: nothing has been pledged until the commitment is
# confirmed, so losing one on a restart costs only the typing.
_drafts = {}

# Admin panel steps (resolve percentages, settings values), keyed by admin id.
_steps = {}


def init(bot, conn, channel_id, war_channel_id, lang='fa', is_admin=None,
         require_owner=None, require_admin=None, answer=None, show=None, log=None,
         next_step=None, back_button=None, title=None, notify_admins=None,
         war_photo=None):
    global _bot, _conn, _CHANNEL, _WAR_CHANNEL, _lang
    global _is_admin, _is_owner, _require_admin, _answer, _show, _log
    global _next_step, _back_button, _title, _notify_admins, _war_photo
    assert lang in STRINGS, f"unsupported lang: {lang}"
    assert set(STRINGS['fa']) == set(STRINGS['en']) == set(STRINGS['tr']), \
        "STRINGS language key sets differ"
    _bot = bot
    _conn = conn
    _CHANNEL = channel_id
    _WAR_CHANNEL = war_channel_id or channel_id
    _lang = lang
    _is_admin = is_admin if is_admin is not None else (lambda uid: False)
    _is_owner = require_owner if require_owner is not None else (lambda uid: False)
    _require_admin = require_admin
    _answer = answer
    _show = show
    _log = log
    _next_step = next_step
    _back_button = back_button
    _title = title or (lambda gid: str(gid))
    _notify_admins = notify_admins
    _war_photo = war_photo
    _migrate()


def set_vehicle_guard(fn):
    """main*.py injects the trade-in-flight check; coalition never imports trade_system."""
    global _vehicle_guard
    _vehicle_guard = fn


def _migrate():
    with _lock:
        _conn.execute('''CREATE TABLE IF NOT EXISTS coalition_campaigns (
            campaign_id  INTEGER PRIMARY KEY AUTOINCREMENT,
            leader_group INTEGER NOT NULL,
            kind         TEXT NOT NULL,
            details      TEXT DEFAULT '',
            origin       TEXT DEFAULT '',
            destination  TEXT DEFAULT '',
            arrival      TEXT DEFAULT '',
            status       TEXT NOT NULL DEFAULT 'open',
            created_at   INTEGER NOT NULL
        )''')
        _conn.execute('''CREATE TABLE IF NOT EXISTS coalition_members (
            campaign_id INTEGER NOT NULL,
            group_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            role        TEXT NOT NULL,
            units       TEXT NOT NULL DEFAULT '{}',
            status      TEXT NOT NULL DEFAULT 'invited',
            updated_at  INTEGER NOT NULL,
            UNIQUE (campaign_id, group_id)
        )''')
        _conn.commit()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _t(string_id, **kw):
    text = STRINGS[_lang][string_id]
    return text.format(**kw) if kw else text


def _esc(text):
    return html.escape(str(text), quote=False) if text else ''


def _answer_query(call, text=None, alert=False):
    try:
        _bot.answer_callback_query(call.id, text, show_alert=alert)
    except Exception:
        pass


def _log_action(actor_id, action, target='', detail=''):
    if _log is None:
        return
    try:
        _log(actor_id, action, target, detail)
    except Exception:
        pass


def _q(sql, params=()):
    with _lock:
        cur = _conn.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def _exec(sql, params=()):
    with _lock:
        _conn.execute(sql, params)
        _conn.commit()


def _now():
    return int(time.time())


def _group_of(user_id):
    """The group a user is lord of, or None."""
    rows = _q("SELECT group_id FROM users WHERE user_id=?", (user_id,))
    return rows[0]['group_id'] if rows else None


def _campaign(cid):
    rows = _q("SELECT * FROM coalition_campaigns WHERE campaign_id=?", (cid,))
    return rows[0] if rows else None


def _members(cid):
    return _q("SELECT * FROM coalition_members WHERE campaign_id=? ORDER BY campaign_id, "
              "rowid", (cid,))


def _member(cid, group_id):
    rows = _q("SELECT * FROM coalition_members WHERE campaign_id=? AND group_id=?",
              (cid, group_id))
    return rows[0] if rows else None


def _settings_value(key, default):
    rows = _q("SELECT value FROM bot_settings WHERE key=?", (key,))
    if not rows:
        return default
    try:
        return int(rows[0]['value'])
    except (TypeError, ValueError):
        return default


def max_allies():
    return _settings_value(COL_KEY, DEFAULT_MAX_ALLIES)


def invite_days():
    return _settings_value(DAYS_KEY, DEFAULT_INVITE_DAYS)


def _active_group_ids(cid, statuses):
    return {m['group_id'] for m in _members(cid) if m['status'] in statuses}


def blocked_groups():
    """Group ids on an open or launched coalition: they can join no other."""
    rows = _q("SELECT DISTINCT m.group_id FROM coalition_members m "
              "JOIN coalition_campaigns c ON c.campaign_id = m.campaign_id "
              "WHERE m.status='joined' AND c.status IN ('open', 'launched')")
    return {row['group_id'] for row in rows}


def _units_of(group_id, units):
    """(key, amount) pairs the country actually holds, capped at what it owns."""
    if not units:
        return []
    keys = [key for key in units if _KEY_RE.match(key)]
    if not keys:
        return []
    # keys are validated against _KEY_RE above, so they are safe to interpolate
    placeholders = ', '.join(keys)
    rows = _q(f"SELECT {placeholders} FROM users WHERE group_id=?", (group_id,))
    if not rows:
        return []
    held = rows[0]
    return [(key, max(0, int(held.get(key) or 0))) for key in keys]


def _label(key):
    return catalog.label(key, _lang)


def _units_text(units):
    lines = [_t('unit_line', name=_esc(_label(key)), n=amount)
             for key, amount in sorted(units.items()) if amount]
    return '\n'.join(lines) if lines else _t('no_units')


def _total_troops(units):
    return sum(amount for amount in units.values())


def _send_group(group_id, text, markup=None):
    try:
        if markup is not None:
            _bot.send_message(group_id, text, parse_mode='HTML', reply_markup=markup)
        else:
            _bot.send_message(group_id, text, parse_mode='HTML')
    except Exception:
        pass


def _user_link(user_id):
    try:
        info = _bot.get_chat(user_id)
        return f"<a href='tg://user?id={user_id}'>{_esc(info.first_name)}</a>"
    except Exception:
        return str(user_id)


def _back_markup(markup=None):
    if _back_button is not None:
        return _back_button(markup or types.InlineKeyboardMarkup(row_width=1))
    return markup


# ---------------------------------------------------------------------------
# Escrow
# ---------------------------------------------------------------------------


def _pledge(group_id, units):
    """Deduct the pledged units inside one transaction, or take nothing.

    Returns True when every unit was still there to take. A refund is the
    same statement with + instead of -, so resolution and cancellation
    cannot half-apply either.
    """
    with _lock:
        for key, amount in units.items():
            if not _KEY_RE.match(key) or amount <= 0:
                return False
        for key, amount in units.items():
            row = _conn.execute(f"SELECT {key} FROM users WHERE group_id=?",
                                (group_id,)).fetchone()
            if row is None or (row[0] or 0) < amount:
                return False
        for key, amount in units.items():
            _conn.execute(f"UPDATE users SET {key} = {key} - ? WHERE group_id=?",
                          (amount, group_id))
        _conn.commit()
        return True


def _return(group_id, units, factor=1.0):
    """Credit back units — survivors after a resolve, everything on a refund."""
    with _lock:
        for key, amount in units.items():
            if not _KEY_RE.match(key) or amount <= 0:
                continue
            given = int(amount * factor) if factor < 1.0 else amount
            if given > 0:
                _conn.execute(f"UPDATE users SET {key} = {key} + ? WHERE group_id=?",
                              (given, group_id))
        _conn.commit()


# ---------------------------------------------------------------------------
# Starting a coalition (the leader)
# ---------------------------------------------------------------------------


def begin(call):
    """The 🤝 Joint button on the campaign type menu."""
    user_id = call.from_user.id
    group_id = _group_of(user_id)
    if group_id is None:
        _answer_query(call, _t('not_lord'), alert=True)
        return
    if group_id in blocked_groups():
        _answer_query(call, _t('already_member'), alert=True)
        return
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton(_t('at_land'), callback_data='cc:k:land'),
               types.InlineKeyboardButton(_t('at_sea'), callback_data='cc:k:sea'))
    _answer_query(call)
    _bot.send_message(call.message.chat.id, _t('kind_prompt'), reply_markup=markup)


def _pick_kind(call, kind):
    if kind not in ('land', 'sea'):
        _answer_query(call, _t('err_generic'))
        return
    user_id = call.from_user.id
    group_id = _group_of(user_id)
    if group_id is None:
        _answer_query(call, _t('not_lord'), alert=True)
        return
    if group_id in blocked_groups():
        _answer_query(call, _t('already_member'), alert=True)
        return
    _drafts[user_id] = {'chat_id': call.message.chat.id, 'group_id': group_id,
                        'kind': kind}
    _answer_query(call)
    _ask_field(user_id, 'details', 'details_prompt', 'origin')


def _ask_field(user_id, field, prompt, nxt):
    draft = _drafts.get(user_id)
    if not draft:
        return
    sent = _bot.send_message(draft['chat_id'], _t(prompt))

    def on_answer(message):
        current = _drafts.get(user_id)
        if not current or field not in ('details', 'origin', 'destination', 'arrival'):
            return
        text = (message.text or '').strip()
        if not text:
            _bot.send_message(current['chat_id'], _t('empty_answer'))
            _ask_field(user_id, field, prompt, nxt)
            return
        current[field] = _esc(text)
        if nxt:
            _ask_field(user_id, nxt, f'{nxt}_prompt', _NEXT_FIELD[nxt])
        else:
            _ask_commitment(user_id)

    _bot.register_next_step_handler(sent, on_answer)


_NEXT_FIELD = {'details': 'origin', 'origin': 'destination',
               'destination': 'arrival', 'arrival': None}


def _unit_keys():
    return [key for key in catalog.keys('unit') if _KEY_RE.match(key)]


def _ask_commitment(user_id):
    """How many of each unit the country will send, one unit per question."""
    draft = _drafts.get(user_id)
    if not draft:
        return
    held = dict(_units_of(draft['group_id'], {key: 1 for key in _unit_keys()}))
    owned = [(key, held.get(key, 0)) for key in _unit_keys() if held.get(key, 0) > 0]
    if not owned:
        _bot.send_message(draft['chat_id'], _t('no_units_owned'))
        _drafts.pop(user_id, None)
        return
    draft['queue'] = owned
    draft['units'] = {}
    _ask_one_unit(user_id)


def _ask_one_unit(user_id):
    draft = _drafts.get(user_id)
    if not draft:
        return
    queue = draft['queue']
    if not queue:
        if draft.get('joining'):
            _finish_join(user_id)
        else:
            _preview_draft(user_id)
        return
    key, maximum = queue[0]
    prompt = _t('commit_prompt', name=_esc(_label(key)), n=maximum)
    sent = _bot.send_message(draft['chat_id'], prompt)

    def on_answer(message):
        current = _drafts.get(user_id)
        if not current or 'queue' not in current:
            return
        text = (message.text or '').strip()
        try:
            amount = int(text)
        except ValueError:
            amount = -1
        if amount < 0 or amount > current['queue'][0][1]:
            _bot.send_message(current['chat_id'], _t('bad_amount', n=current['queue'][0][1]))
            _ask_one_unit(user_id)
            return
        if amount:
            current['units'][current['queue'][0][0]] = amount
        current['queue'] = current['queue'][1:]
        _ask_one_unit(user_id)

    _bot.register_next_step_handler(sent, on_answer)


def _preview_draft(user_id):
    draft = _drafts.get(user_id)
    if not draft:
        return
    text = (_t('draft_preview', kind=_t('at_' + draft['kind']),
               dest=_esc(draft.get('destination', '')), when=_esc(draft.get('arrival', '')))
            + '\n' + _units_text(draft['units']))
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton(_t('btn_confirm'), callback_data='cc:go'),
               types.InlineKeyboardButton(_t('btn_cancel'), callback_data='cc:ax'))
    _bot.send_message(draft['chat_id'], text, parse_mode='HTML', reply_markup=markup)


def _confirm(call):
    user_id = call.from_user.id
    draft = _drafts.pop(user_id, None)
    if not draft or 'units' not in draft:
        _answer_query(call, _t('expired_draft'), alert=True)
        return
    group_id = draft['group_id']
    if not draft['units']:
        _answer_query(call, _t('no_units_committed'), alert=True)
        return
    if group_id in blocked_groups():
        _answer_query(call, _t('already_member'), alert=True)
        return
    if not _check_vehicles(group_id, draft['kind'], draft['units']):
        _answer_query(call, _t('trade_block_' + _vehicle_kind(draft['units'])),
                      alert=True)
        return
    if not _pledge(group_id, draft['units']):
        _answer_query(call, _t('pledge_failed'), alert=True)
        return
    now = _now()
    with _lock:
        cur = _conn.execute(
            "INSERT INTO coalition_campaigns (leader_group, kind, details, origin, "
            "destination, arrival, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'open', ?)",
            (group_id, draft['kind'], draft.get('details', ''), draft.get('origin', ''),
             draft.get('destination', ''), draft.get('arrival', ''), now))
        cid = cur.lastrowid
        _conn.execute(
            "INSERT INTO coalition_members (campaign_id, group_id, user_id, role, units, "
            "status, updated_at) VALUES (?, ?, ?, 'leader', ?, 'joined', ?)",
            (cid, group_id, user_id, json.dumps(draft['units']), now))
        _conn.commit()
    _log_action(user_id, 'coalition_open', _title(group_id),
                f'{draft["kind"]} -> {draft.get("destination", "")}')
    _answer_query(call)
    _bot.send_message(draft['chat_id'], _t('opened'))
    _ally_picker(call, cid)


def _vehicle_kind(units):
    return 'sea' if SHIP_KEYS & set(units) else 'land'


def _check_vehicles(group_id, kind, units):
    """Ships/caravans cannot be pledged while the matching trade is in flight."""
    if _vehicle_guard is None:
        return True
    if SHIP_KEYS & set(units) and _vehicle_guard(group_id, 'sea'):
        return False
    if CARAVAN_KEYS & set(units) and _vehicle_guard(group_id, 'land'):
        return False
    return True


def _cancel_draft(call):
    _drafts.pop(call.from_user.id, None)
    _answer_query(call)
    _bot.send_message(call.message.chat.id, _t('draft_cancelled'))


# ---------------------------------------------------------------------------
# Invites
# ---------------------------------------------------------------------------


def _ally_picker(call, cid):
    campaign = _campaign(cid)
    if not campaign or campaign['status'] != 'open':
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    user_id = call.from_user.id
    member = _member(cid, campaign['leader_group'])
    if not member or member['user_id'] != user_id:
        _answer_query(call, _t('not_leader'), alert=True)
        return
    taken = _active_group_ids(cid, ('invited', 'joined'))
    others = [row['group_id'] for row in _q(
        "SELECT DISTINCT group_id FROM users WHERE group_id != ? ORDER BY group_id",
        (campaign['leader_group'],)) if row['group_id'] not in taken]
    cap = max_allies()
    allies = len(taken - {campaign['leader_group']})
    markup = types.InlineKeyboardMarkup(row_width=1)
    for gid in others:
        if allies >= cap:
            break
        markup.add(types.InlineKeyboardButton(_title(gid), callback_data=f'cc:iv:{cid}:{gid}'))
    markup.add(types.InlineKeyboardButton(_t('btn_board'), callback_data=f'cc:bd:{cid}'))
    text = _t('pick_allies', cap=cap, left=max(0, cap - allies))
    _bot.send_message(call.message.chat.id, text, reply_markup=markup)
    _answer_query(call)


def _invite(call, cid, gid):
    campaign = _campaign(cid)
    user_id = call.from_user.id
    if not campaign or campaign['status'] != 'open':
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    leader = _member(cid, campaign['leader_group'])
    if not leader or leader['user_id'] != user_id:
        _answer_query(call, _t('not_leader'), alert=True)
        return
    existing = _member(cid, gid)
    if existing and existing['status'] in ('invited', 'joined'):
        _answer_query(call, _t('already_invited'), alert=True)
        return
    allies = len(_active_group_ids(cid, ('invited', 'joined')) - {campaign['leader_group']})
    if allies >= max_allies():
        _answer_query(call, _t('cap_full'), alert=True)
        return
    if gid in blocked_groups():
        _answer_query(call, _t('target_busy'), alert=True)
        return
    if not _q("SELECT 1 FROM users WHERE group_id=?", (gid,)):
        _answer_query(call, _t('not_registered'), alert=True)
        return
    with _lock:
        if existing:
            # a declined or expired invite can be asked again
            _conn.execute("UPDATE coalition_members SET status='invited', user_id=0, "
                          "units='{}', updated_at=? WHERE campaign_id=? AND group_id=?",
                          (_now(), cid, gid))
        else:
            _conn.execute(
                "INSERT INTO coalition_members (campaign_id, group_id, user_id, role, units, "
                "status, updated_at) VALUES (?, ?, 0, 'ally', '{}', 'invited', ?)",
                (cid, gid, _now()))
        _conn.commit()
    _log_action(user_id, 'coalition_invite', _title(gid), _title(campaign['leader_group']))
    _answer_query(call, _t('invite_sent'))
    _send_group(gid, _t('invite_msg', leader=_esc(_title(campaign['leader_group'])),
                        kind=_t('at_' + campaign['kind']),
                        dest=_esc(campaign.get('destination', '')),
                        when=_esc(campaign.get('arrival', ''))),
                markup=_join_markup(cid))


def _join_markup(cid):
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton(_t('btn_join'), callback_data=f'cc:join:{cid}'),
               types.InlineKeyboardButton(_t('btn_decline'), callback_data=f'cc:dec:{cid}'))
    return markup


def _join(call, cid):
    user_id = call.from_user.id
    group_id = _group_of(user_id)
    campaign = _campaign(cid)
    if not campaign:
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    member = _member(cid, group_id) if group_id is not None else None
    if member is None or member['status'] != 'invited':
        _answer_query(call, _t('no_invite'), alert=True)
        return
    if campaign['status'] != 'open':
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    if _now() > member['updated_at'] + invite_days() * 86400:
        _exec("UPDATE coalition_members SET status='expired', updated_at=? "
              "WHERE campaign_id=? AND group_id=?", (_now(), cid, group_id))
        _answer_query(call, _t('invite_expired'), alert=True)
        return
    if group_id in blocked_groups():
        _answer_query(call, _t('already_member'), alert=True)
        return
    _drafts[user_id] = {'chat_id': call.message.chat.id, 'group_id': group_id,
                        'cid': cid, 'joining': True}
    _answer_query(call)
    _bot.send_message(call.message.chat.id, _t('join_ask'))
    _ask_commitment(user_id)


def _finish_join(user_id):
    """Escrow the joining lord's pledge and flip their row to 'joined'."""
    draft = _drafts.pop(user_id, None)
    if not draft or not draft.get('joining') or not draft.get('cid'):
        return None
    cid, group_id = draft['cid'], draft['group_id']
    if not draft['units']:
        _send_group(draft['chat_id'], _t('no_units_committed'))
        return None
    if not _check_vehicles(group_id, _campaign(cid)['kind'], draft['units']):
        _send_group(draft['chat_id'], _t('trade_block_' + _vehicle_kind(draft['units'])))
        return None
    if not _pledge(group_id, draft['units']):
        _send_group(draft['chat_id'], _t('pledge_failed'))
        return None
    _exec("UPDATE coalition_members SET user_id=?, units=?, status='joined', updated_at=? "
          "WHERE campaign_id=? AND group_id=?",
          (user_id, json.dumps(draft['units']), _now(), cid, group_id))
    _log_action(user_id, 'coalition_join', _title(group_id), str(cid))
    campaign = _campaign(cid)
    _send_group(draft['chat_id'], _t('joined'))
    _send_group(campaign['leader_group'],
                _t('ally_joined', country=_esc(_title(group_id))))
    return cid


def _decline(call, cid):
    user_id = call.from_user.id
    group_id = _group_of(user_id)
    campaign = _campaign(cid)
    member = _member(cid, group_id) if group_id is not None else None
    if not campaign or member is None or member['status'] != 'invited':
        _answer_query(call, _t('no_invite'), alert=True)
        return
    _exec("UPDATE coalition_members SET status='declined', user_id=?, updated_at=? "
          "WHERE campaign_id=? AND group_id=?", (user_id, _now(), cid, group_id))
    _log_action(user_id, 'coalition_decline', _title(group_id), str(cid))
    _answer_query(call)
    _bot.send_message(call.message.chat.id, _t('declined'))
    _send_group(campaign['leader_group'], _t('ally_declined',
                                              country=_esc(_title(group_id))))


# ---------------------------------------------------------------------------
# The leader's board: launch and cancel
# ---------------------------------------------------------------------------


def _board_markup(campaign):
    cid = campaign['campaign_id']
    markup = types.InlineKeyboardMarkup(row_width=2)
    if campaign['status'] == 'open':
        markup.add(types.InlineKeyboardButton(_t('btn_invite'), callback_data=f'cc:al:{cid}'))
        markup.add(types.InlineKeyboardButton(_t('btn_launch'), callback_data=f'cc:ln:{cid}'))
        markup.add(types.InlineKeyboardButton(_t('btn_cancel'), callback_data=f'cc:cx:{cid}'))
    return markup


def _board_text(campaign):
    lines = []
    for member in _members(campaign['campaign_id']):
        if member['status'] in ('declined', 'expired'):
            continue
        units = json.loads(member['units'] or '{}')
        role = _t('role_leader' if member['role'] == 'leader' else 'role_ally')
        state = _t('m_invited') if member['status'] == 'invited' else ''
        lines.append(_t('member_line', country=_esc(_title(member['group_id'])),
                        role=role, units=_esc(_units_text(units)), state=state))
    return _t('board', cid=campaign['campaign_id'], kind=_t('at_' + campaign['kind']),
              dest=_esc(campaign.get('destination', '')),
              when=_esc(campaign.get('arrival', '')),
              status=_t('st_' + campaign['status']), members='\n'.join(lines))


def _board(call, cid):
    campaign = _campaign(cid)
    if not campaign:
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    _answer_query(call)
    _bot.send_message(call.message.chat.id, _board_text(campaign), parse_mode='HTML',
                      reply_markup=_board_markup(campaign))


def _launch(call, cid):
    user_id = call.from_user.id
    campaign = _campaign(cid)
    if not campaign or campaign['status'] != 'open':
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    leader = _member(cid, campaign['leader_group'])
    if not leader or leader['user_id'] != user_id:
        _answer_query(call, _t('not_leader'), alert=True)
        return
    _exec("UPDATE coalition_campaigns SET status='launched' WHERE campaign_id=?", (cid,))
    campaign = _campaign(cid)
    _log_action(user_id, 'coalition_launch', _title(campaign['leader_group']), str(cid))
    _announce(campaign)
    for member in _members(cid):
        if member['status'] == 'joined':
            _send_group(member['group_id'], _t('launched_member',
                                               dest=_esc(campaign.get('destination', ''))))
    _answer_query(call)
    _bot.send_message(call.message.chat.id, _t('launched'))


def _announce(campaign):
    """War channel: who is marching. Numbers ride only in the admin report."""
    joined = [m for m in _members(campaign['campaign_id']) if m['status'] == 'joined']
    names = ', '.join(_esc(_title(m['group_id'])) for m in joined)
    headline = _t('war_headline', countries=names,
                  dest=_esc(campaign.get('destination', '')),
                  kind=_t('at_' + campaign['kind']),
                  when=_esc(campaign.get('arrival', '')))
    report = headline + '\n' + _t('details_line', details=_esc(campaign.get('details', '')))
    for member in joined:
        units = json.loads(member['units'] or '{}')
        report += '\n' + _t('report_member', country=_esc(_title(member['group_id'])),
                            units=_esc(_units_text(units)))
    if _notify_admins is not None:
        _notify_admins(report, parse_mode='HTML')
    photo = _war_photo(campaign['kind']) if _war_photo is not None else ''
    if photo:
        _bot.send_photo(_WAR_CHANNEL, photo, caption=headline, parse_mode='HTML')
    else:
        _bot.send_message(_WAR_CHANNEL, headline, parse_mode='HTML')


def _cancel_campaign(call, cid):
    user_id = call.from_user.id
    campaign = _campaign(cid)
    if not campaign:
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    leader = _member(cid, campaign['leader_group'])
    if not leader or leader['user_id'] != user_id:
        _answer_query(call, _t('not_leader'), alert=True)
        return
    if campaign['status'] != 'open':
        _answer_query(call, _t('cannot_cancel'), alert=True)
        return
    _resolve_cancel(campaign, user_id, leader_initiated=True)
    _answer_query(call)
    _bot.send_message(call.message.chat.id, _t('cancelled'))


def _resolve_cancel(campaign, actor_id, leader_initiated=False):
    """Refund every commitment and close the campaign."""
    cid = campaign['campaign_id']
    with _lock:
        for member in _members(cid):
            if member['status'] != 'joined':
                continue
            units = json.loads(member['units'] or '{}')
            _return(member['group_id'], units)
            _conn.execute("UPDATE coalition_members SET status='returned', updated_at=? "
                          "WHERE campaign_id=? AND group_id=?",
                          (_now(), cid, member['group_id']))
        _conn.execute("UPDATE coalition_campaigns SET status='cancelled' "
                      "WHERE campaign_id=?", (cid,))
        _conn.commit()
    _log_action(actor_id, 'coalition_cancel', _title(campaign['leader_group']), str(cid))
    for member in _members(cid):
        if member['group_id'] != campaign['leader_group']:
            _send_group(member['group_id'], _t('cancel_notice'))


# ---------------------------------------------------------------------------
# Player callback entry point
# ---------------------------------------------------------------------------


def handle_callback(call):
    """Dispatch 'cc:' callbacks. main*.py has already checked the feature."""
    parts = call.data.split(':')
    op = parts[1] if len(parts) > 1 else ''
    if op == 'new':
        begin(call)
    elif op == 'k':
        _pick_kind(call, parts[2] if len(parts) > 2 else '')
    elif op == 'go':
        _confirm(call)
    elif op == 'ax':
        _cancel_draft(call)
    elif op == 'al':
        _ally_picker(call, int(parts[2]))
    elif op == 'iv':
        _invite(call, int(parts[2]), int(parts[3]))
    elif op == 'join':
        _join(call, int(parts[2]))
    elif op == 'dec':
        _decline(call, int(parts[2]))
    elif op == 'bd':
        _board(call, int(parts[2]))
    elif op == 'ln':
        _launch(call, int(parts[2]))
    elif op == 'cx':
        _cancel_campaign(call, int(parts[2]))
    else:
        _answer_query(call, _t('err_generic'))


# ---------------------------------------------------------------------------
# Admin panel screens
# ---------------------------------------------------------------------------


def handle(call, parts):
    """The 'ap:col…' ops the panel dispatches here."""
    if _require_admin and not _require_admin(call):
        return
    op = parts[1] if len(parts) > 1 else 'col'
    if op == 'col':
        _panel_list(call)
    elif op == 'colv':
        _panel_view(call, int(parts[2]))
    elif op == 'colr':
        _panel_resolve(call, int(parts[2]))
    elif op == 'colc':
        _panel_cancel_confirm(call, int(parts[2]))
    elif op == 'colcc':
        _panel_cancel_apply(call, int(parts[2]))
    elif op == 'cols':
        _panel_settings(call)
    elif op == 'colsm':
        _panel_ask_max(call)
    elif op == 'colsd':
        _panel_ask_days(call)
    else:
        _answer_query(call, _t('err_generic'))


def _panel_home_markup():
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(types.InlineKeyboardButton(_t('btn_settings'), callback_data='ap:cols'))
    if _back_button is not None:
        return _back_button(markup)
    return markup


def _panel_list(call):
    rows = _q("SELECT * FROM coalition_campaigns WHERE status IN ('open', 'launched') "
              "ORDER BY campaign_id DESC")
    lines = [_t('col_row', cid=r['campaign_id'], kind=_t('at_' + r['kind']),
                dest=_esc(r.get('destination', '')), status=_t('st_' + r['status']))
             for r in rows]
    text = _t('col_title', rows='\n'.join(lines) if lines else _t('col_none'))
    markup = types.InlineKeyboardMarkup(row_width=1)
    for r in rows:
        markup.add(types.InlineKeyboardButton(
            _t('col_button', cid=r['campaign_id'], dest=r.get('destination', '')),
            callback_data=f'ap:colv:{r["campaign_id"]}'))
    markup.add(types.InlineKeyboardButton(_t('btn_settings'), callback_data='ap:cols'))
    _show(call, text, _back_markup(markup))
    _answer_query(call)


def _panel_view(call, cid):
    campaign = _campaign(cid)
    if not campaign:
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    markup = types.InlineKeyboardMarkup(row_width=1)
    if campaign['status'] == 'launched':
        markup.add(types.InlineKeyboardButton(_t('btn_resolve'), callback_data=f'ap:colr:{cid}'))
        if _is_owner(call.from_user.id):
            markup.add(types.InlineKeyboardButton(_t('btn_cancel'),
                                                  callback_data=f'ap:colc:{cid}'))
    elif campaign['status'] == 'open':
        markup.add(types.InlineKeyboardButton(_t('btn_cancel'), callback_data=f'ap:colc:{cid}'))
    markup.add(types.InlineKeyboardButton(_t('btn_back_list'), callback_data='ap:col'))
    _show(call, _board_text(campaign), _back_markup(markup))
    _answer_query(call)


def _panel_resolve(call, cid):
    """A survival percentage per participant, applied in one transaction."""
    campaign = _campaign(cid)
    if not campaign or campaign['status'] != 'launched':
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    members = [m for m in _members(cid) if m['status'] == 'joined']
    if not members:
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    _steps[call.from_user.id] = {'cid': cid, 'members': members, 'pcts': {}}
    _answer_query(call)
    _ask_survival(call.from_user.id, call.message.chat.id)


def _ask_survival(admin_id, chat_id):
    step = _steps.get(admin_id)
    if not step or not step['members']:
        _apply_resolution(admin_id)
        return
    member = step['members'][0]
    units = json.loads(member['units'] or '{}')
    sent = _bot.send_message(
        chat_id, _t('resolve_prompt', country=_esc(_title(member['group_id'])),
                    units=_esc(_units_text(units))))

    def on_answer(message):
        current = _steps.get(admin_id)
        if not current:
            return
        try:
            pct = int((message.text or '').strip())
        except ValueError:
            pct = -1
        if not 0 <= pct <= 100:
            _bot.send_message(chat_id, _t('bad_pct'))
            _ask_survival(admin_id, chat_id)
            return
        current['pcts'][current['members'][0]['group_id']] = pct
        current['members'] = current['members'][1:]
        _ask_survival(admin_id, chat_id)

    _next_step(sent, admin_id, on_answer) if _next_step else \
        _bot.register_next_step_handler(sent, on_answer)


def _apply_resolution(admin_id):
    step = _steps.pop(admin_id, None)
    if not step:
        return
    cid = step['cid']
    campaign = _campaign(cid)
    if not campaign or campaign['status'] != 'launched':
        return
    with _lock:
        for member in _members(cid):
            if member['status'] != 'joined':
                continue
            units = json.loads(member['units'] or '{}')
            factor = step['pcts'].get(member['group_id'], 100) / 100.0
            _return(member['group_id'], units, factor)
            _conn.execute("UPDATE coalition_members SET status='returned', updated_at=? "
                          "WHERE campaign_id=? AND group_id=?",
                          (_now(), cid, member['group_id']))
        _conn.execute("UPDATE coalition_campaigns SET status='resolved' "
                      "WHERE campaign_id=?", (cid,))
        _conn.commit()
    _log_action(admin_id, 'coalition_resolve', _title(campaign['leader_group']), str(cid))
    for member in _members(cid):
        pct = step['pcts'].get(member['group_id'])
        if member['status'] == 'returned' and pct is not None:
            _send_group(member['group_id'],
                        _t('resolved_member', pct=pct,
                           dest=_esc(campaign.get('destination', ''))))


def _panel_cancel_confirm(call, cid):
    campaign = _campaign(cid)
    if not campaign or campaign['status'] not in ('open', 'launched'):
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    if campaign['status'] == 'launched' and not _is_owner(call.from_user.id):
        _answer_query(call, _t('owner_only_cancel'), alert=True)
        return
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(types.InlineKeyboardButton(_t('btn_cancel_yes'), callback_data=f'ap:colcc:{cid}'),
               types.InlineKeyboardButton(_t('btn_back_list'), callback_data='ap:col'))
    _show(call, _t('cancel_confirm'), _back_markup(markup))
    _answer_query(call)


def _panel_cancel_apply(call, cid):
    campaign = _campaign(cid)
    if not campaign or campaign['status'] not in ('open', 'launched'):
        _answer_query(call, _t('campaign_gone'), alert=True)
        return
    if campaign['status'] == 'launched' and not _is_owner(call.from_user.id):
        _answer_query(call, _t('owner_only_cancel'), alert=True)
        return
    _resolve_cancel(campaign, call.from_user.id)
    _panel_list(call)


def _panel_settings(call):
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(types.InlineKeyboardButton(_t('set_max', n=max_allies()),
                                          callback_data='ap:colsm'))
    markup.add(types.InlineKeyboardButton(_t('set_days', n=invite_days()),
                                          callback_data='ap:colsd'))
    _show(call, _t('settings_title'), _back_markup(markup))
    _answer_query(call)


def _panel_ask_max(call):
    step = {'stage': 'max'}
    _ask_setting(call, step, _t('ask_max', n=MAX_ALLIES_LIMIT))


def _panel_ask_days(call):
    step = {'stage': 'days'}
    _ask_setting(call, step, _t('ask_days'))


def _ask_setting(call, step, prompt):
    admin_id = call.from_user.id
    _steps[admin_id] = step
    _answer_query(call)
    sent = _bot.send_message(call.message.chat.id, prompt)

    def on_answer(message):
        current = _steps.get(admin_id)
        if not current or 'stage' not in current:
            return
        try:
            value = int((message.text or '').strip())
        except ValueError:
            value = -1
        if current['stage'] == 'max':
            ok = 0 <= value <= MAX_ALLIES_LIMIT
        else:
            ok = 1 <= value <= 365
        if not ok:
            _bot.send_message(call.message.chat.id, _t('bad_setting'))
            return
        key = COL_KEY if current['stage'] == 'max' else DAYS_KEY
        _exec("INSERT OR REPLACE INTO bot_settings (key, value) VALUES (?, ?)",
              (key, str(value)))
        _steps.pop(admin_id, None)
        _log_action(admin_id, 'coalition_config', key, str(value))
        _bot.send_message(call.message.chat.id, _t('setting_saved'))

    if _next_step:
        _next_step(sent, admin_id, on_answer)
    else:
        _bot.register_next_step_handler(sent, on_answer)
