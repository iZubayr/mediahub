use crate::{
    App,
    db::Job,
    media::{Source, links},
    telegram::Rejected,
};
use anyhow::{Context, Result};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{sync::LazyLock, time::Duration};
use uuid::Uuid;

#[cfg(test)]
#[path = "spec/templates.rs"]
mod templates;

#[derive(Deserialize)]
struct Text {
    key: String,
    label: String,
    default: String,
    help: String,
    group: String,
    group_label: String,
}
#[derive(Deserialize)]
pub struct Limit {
    key: String,
    label: String,
    help: String,
    pub min_value: i32,
    pub max_value: i32,
}
static TEXTS: LazyLock<Vec<Text>> =
    LazyLock::new(|| serde_json::from_str(include_str!("../assets/texts.json")).unwrap());
static LIMITS: LazyLock<Vec<Limit>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../assets/runtime_settings.json")).unwrap()
});
pub fn limit(k: &str) -> Option<&'static Limit> {
    LIMITS.iter().find(|l| l.key == k)
}
fn definition(k: &str) -> Option<&'static Text> {
    TEXTS.iter().find(|x| x.key == k)
}
fn button(label: &str, action: &str) -> Value {
    json!([{"text":label,"callback_data":format!("admin:{action}")}])
}
const ADMIN: &str = "🛠 Boshqaruv paneli";
pub(crate) const SONG_LIMITS: [&str; 3] = [
    "music_concurrency",
    "music_full_concurrency",
    "audio_concurrency",
];
type Channel = (i64, String, Option<String>, Option<String>);

fn channel_ref(value: &str) -> Option<String> {
    let name = value.strip_prefix('@').or_else(|| {
        ["https://t.me/", "http://t.me/", "t.me/"]
            .into_iter()
            .find_map(|prefix| {
                value
                    .get(..prefix.len())?
                    .eq_ignore_ascii_case(prefix)
                    .then(|| value[prefix.len()..].trim_start_matches('/'))
            })
    });
    if let Some(name) = name {
        return (!name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_'))
            .then(|| format!("@{name}"));
    }
    let digits = value.strip_prefix('-').unwrap_or(value);
    if digits.len() > 19 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    value
        .parse::<i64>()
        .ok()
        .filter(|id| *id != 0)
        .map(|id| id.to_string())
}

fn valid_template(def: &Text, value: &str) -> bool {
    let max = if def.key.starts_with("media_caption") {
        400
    } else {
        3500
    };
    if value.trim().is_empty() || value.encode_utf16().count() > max {
        return false;
    }
    let mut rest = value;
    while let Some((before, tail)) = rest.split_once('{') {
        let Some((k, after)) = tail.split_once('}') else {
            return false;
        };
        if before.contains('}')
            || !(def.default.contains(&format!("{{{k}}}"))
                || k == "detail" && def.help.contains("{detail}"))
        {
            return false;
        }
        rest = after
    }
    !rest.contains('}')
}
impl App {
    // Older deployments may still have "open the link below" saved in
    // PostgreSQL. Leave admin edits intact, but don't advertise a missing link.
    pub(crate) async fn song_result_text(&self, key: &str) -> String {
        let custom = self.text(key).await;
        let lower = custom.to_ascii_lowercase();
        if [
            "youtube", "youtu.be", "http://", "https://", "havola", "<a ",
        ]
        .iter()
        .any(|s| lower.contains(s))
            && let Some(text) = definition(key)
        {
            return text.default.clone();
        }
        custom
    }

    pub async fn text(&self, k: &str) -> String {
        if let Some(v) = self.messages.get(k) {
            return v;
        }
        let mut v = sqlx::query_scalar::<_, String>(
            "SELECT text_value FROM mediahub_texts WHERE text_key=$1",
        )
        .bind(k)
        .fetch_optional(&self.db)
        .await
        .ok()
        .flatten()
        .unwrap_or_else(|| {
            definition(k)
                .map(|d| d.default.clone())
                .unwrap_or_else(|| k.into())
        });
        if k == "help" && self.cfg.provider != "disabled" {
            let custom: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT FROM mediahub_texts WHERE text_key='_help_template_v2')",
            )
            .fetch_one(&self.db)
            .await
            .unwrap_or(false);
            if !custom {
                v.push_str(
                    "\n\nOchiq profilning faol storisini yuklash uchun uning havolasini yuboring.",
                )
            }
        }
        self.messages.put(k.into(), v.clone(), 15);
        v
    }
    async fn channels(&self) -> Result<Vec<Channel>> {
        Ok(sqlx::query_as("SELECT channel_id,chat_ref,title,invite_link FROM mediahub_force_sub_channels ORDER BY channel_id").fetch_all(&self.db).await?)
    }
    pub async fn subscribed(&self, user: i64, chat: Option<i64>) -> Result<bool> {
        if self.cfg.admins.contains(&user) {
            return Ok(true);
        }
        let mut buttons = vec![];
        for (_, name, title, url) in self.channels().await? {
            let member = self
                .tg("getChatMember", json!({"chat_id":name,"user_id":user}))
                .await?;
            if !matches!(
                member["status"].as_str(),
                Some("creator" | "administrator" | "member")
            ) && member["is_member"] != true
            {
                buttons.push(json!([{"text":title.as_deref().unwrap_or(&name),"url":url.unwrap_or_else(||format!("https://t.me/{}",name.trim_start_matches('@')))}]))
            }
        }
        if buttons.is_empty() {
            return Ok(true);
        }
        if let Some(chat) = chat {
            buttons.push(json!([{"text":"✅ Tekshirish","callback_data":"force_sub_check"}]));
            self.message(
                chat,
                &self.text("force_sub_prompt").await,
                json!({"inline_keyboard":buttons}),
            )
            .await?;
        }
        Ok(false)
    }
    async fn save_limits(&self, id: i64, keys: &[&str], value: i32) -> Result<()> {
        // The shortcut changes all three gates or none, including on a DB error.
        let _write = self.settings_lock.write().await;
        sqlx::query(
            "INSERT INTO mediahub_runtime_settings(setting_key,setting_value,updated_by)
             SELECT unnest($1::text[]),$2,$3 ON CONFLICT(setting_key) DO UPDATE
             SET setting_value=$2,updated_by=$3,updated_at=now()",
        )
        .bind(keys)
        .bind(value)
        .bind(id)
        .execute(&self.db)
        .await?;
        for key in keys {
            self.audio.resize(key, value);
            self.settings.put((*key).into(), value, 10);
        }
        Ok(())
    }
    async fn panel(&self, id: i64, action: &str, panel_id: Option<i64>) -> Result<()> {
        let mut rows = vec![];
        let (cmd, k) = action.split_once(':').unwrap_or((action, ""));
        // Old keyboards can refer to keys that no longer exist. Acknowledge
        // the click without opening a prompt or changing the current one.
        let valid = match cmd {
            "dotext" | "edittext" | "resettext" => definition(k).is_some(),
            "dolimit" | "editlimit" | "resetlimit" => limit(k).is_some(),
            "songs" => action == "songs" || matches!(k, "1" | "2" | "3" | "4" | "5"),
            "texts" => k.is_empty() || TEXTS.iter().any(|d| d.group == k),
            "rmchannelid" => k.parse::<i64>().is_ok_and(|n| n > 0 && n.to_string() == k),
            _ => cmd == action,
        };
        if !valid {
            return Ok(());
        }
        let pending = format!("admin:{id}");
        let mut back = "home".to_string();
        let mut text = String::new();
        match cmd {
            "home" | "story" => {
                text = ADMIN.into();
                for (label, a) in [
                    ("📊 Statistika", "stats"),
                    ("📢 Xabar yuborish", "broadcast"),
                    ("📡 Majburiy obuna kanallari", "channels"),
                    ("✏️ Matnlar", "texts"),
                    ("⚙️ Limitlar", "limits"),
                ] {
                    rows.push(button(label, a))
                }
            }
            "stats" => {
                let (a,b,c):(i64,i64,i64)=sqlx::query_as("SELECT count(*),count(*) FILTER(WHERE NOT is_blocked),count(*) FILTER(WHERE last_seen_at>now()-interval '1 day') FROM mediahub_users").fetch_one(&self.db).await?;
                text = format!("📊 Jami {a} foydalanuvchi\nFaol {b}\nOxirgi 24 soatda {c}");
            }
            "channels" | "rmchannelid" => {
                if let Ok(n) = k.parse::<i64>()
                    && cmd == "rmchannelid"
                {
                    sqlx::query("DELETE FROM mediahub_force_sub_channels WHERE channel_id=$1")
                        .bind(n)
                        .execute(&self.db)
                        .await?;
                }
                text = "Majburiy obuna kanallari".into();
                for (n, name, title, _) in self.channels().await? {
                    rows.push(button(
                        &format!("❌ {}", title.unwrap_or(name)),
                        &format!("rmchannelid:{n}"),
                    ))
                }
                rows.push(button("➕ Kanal qo‘shish", "addchannel"));
            }
            "texts" => {
                text = "Tahrirlamoqchi bo‘lgan matnni tanlang".into();
                let mut seen = std::collections::HashSet::new();
                for d in TEXTS.iter() {
                    if k.is_empty() && seen.insert(&d.group) {
                        rows.push(button(&d.group_label, &format!("texts:{}", d.group)))
                    } else if d.group == k {
                        back = "texts".into();
                        rows.push(button(&d.label, &format!("edittext:{}", d.key)))
                    }
                }
            }
            "limits" => {
                text = "Limitni tanlang".into();
                rows.push(button("🎵 Bir vaqtdagi qo‘shiqlar", "songs"));
                for d in LIMITS.iter() {
                    rows.push(button(&d.label, &format!("editlimit:{}", d.key)))
                }
            }
            "songs" => {
                if !k.is_empty() {
                    self.save_limits(id, &SONG_LIMITS, k.parse()?).await?;
                }
                back = "limits".into();
                let [requests, youtube, audio] = self.load_settings(SONG_LIMITS).await;
                let limit = requests.min(youtube).min(audio);
                let (active, waiting) = self.audio.usage();
                text = format!(
                    "🎵 Bir vaqtdagi qo‘shiqlar — {limit}\nFaol audio so‘rovlari — {active}\nNavbatda — {waiting}\n\nSo‘rovlar — {requests}\nYouTube — {youtube}\nAudio ishlovi — {audio}\n\nSonni tanlasangiz, uchala limit birga o‘zgaradi. Boshlangan ishlar tugaydi, qolganlar navbatda kutadi."
                );
                if self.cfg.updates < limit as usize {
                    text.push_str(&format!("\n\nTelegram ishchilari soni {} ta. Bu bir vaqtda bajariladigan so‘rovlarni cheklaydi.", self.cfg.updates));
                }
                let choices: Vec<_> = (1..=5)
                    .map(|n| {
                        let label = if [requests, youtube, audio] == [n; 3] {
                            format!("✓ {n}")
                        } else {
                            n.to_string()
                        };
                        json!({"text":label, "callback_data":format!("admin:songs:{n}")})
                    })
                    .collect();
                rows.push(Value::Array(choices));
                rows.push(button("🔄 Yangilash", "songs"));
            }
            "edittext" | "resettext" | "togglecaptionlink" => {
                let k = if cmd == "togglecaptionlink" {
                    "media_caption_link_text"
                } else {
                    k
                };
                let def = definition(k).context("text")?;
                if cmd == "resettext" {
                    sqlx::query("DELETE FROM mediahub_texts WHERE text_key=$1 OR ($1='help' AND text_key='_help_template_v2')").bind(k).execute(&self.db).await?;
                    self.messages.remove(k)
                }
                if cmd == "togglecaptionlink" {
                    sqlx::query("INSERT INTO mediahub_runtime_settings(setting_key,setting_value,updated_by) VALUES ('caption_link_enabled',0,$1) ON CONFLICT(setting_key) DO UPDATE SET setting_value=1-mediahub_runtime_settings.setting_value,updated_at=now(),updated_by=$1").bind(id).execute(&self.db).await?;
                    self.settings.remove("caption_link_enabled")
                }
                back = format!("texts:{}", def.group);
                text = format!("{}\n{}\n\n{}", def.label, def.help, self.text(k).await);
                rows.push(button("✏️ Tahrirlash", &format!("dotext:{k}")));
                rows.push(button("↩️ Standart", &format!("resettext:{k}")));
                if k.starts_with("media_caption") {
                    rows.push(button(
                        if self.setting("caption_link_enabled").await == 1 {
                            "Havolani yashirish"
                        } else {
                            "Havolani ko‘rsatish"
                        },
                        "togglecaptionlink",
                    ))
                }
            }
            "editlimit" | "resetlimit" => {
                let l = limit(k).context("limit")?;
                if cmd == "resetlimit" {
                    let _write = self.settings_lock.write().await;
                    sqlx::query("DELETE FROM mediahub_runtime_settings WHERE setting_key=$1")
                        .bind(k)
                        .execute(&self.db)
                        .await?;
                    self.settings.remove(k);
                    if let Some(default) = self.cfg.defaults.get(k) {
                        self.audio.resize(k, *default);
                    }
                }
                back = "limits".into();
                text = format!(
                    "{} — {}\n{}\n{} … {}",
                    l.label,
                    self.setting(k).await,
                    l.help,
                    l.min_value,
                    l.max_value
                );
                rows.push(button("✏️ Tahrirlash", &format!("dolimit:{k}")));
                rows.push(button("↩️ Standart", &format!("resetlimit:{k}")));
            }
            "broadcast" | "addchannel" | "dotext" | "dolimit" => {
                text.push_str(match cmd {
                    "broadcast" => "Barcha foydalanuvchilarga yuboriladigan matnni kiriting.",
                    "addchannel" => "@kanal, t.me/kanal yoki kanal ID sini kiriting.",
                    "dotext" => "Yangi matnni kiriting.",
                    _ => "Yangi limitni kiriting.",
                });
                text.push_str("\nBekor qilish uchun /cancel");
            }
            _ => return Ok(()),
        }
        if !matches!(cmd, "home" | "story") {
            rows.push(button("⬅️ Orqaga", &back))
        }
        let markup = json!({"inline_keyboard":rows});
        let message_id = if let Some(message_id) = panel_id {
            match self
                .tg(
                    "editMessageText",
                    json!({
                        "chat_id":id,"message_id":message_id,"text":text,"reply_markup":markup,
                        "link_preview_options":{"is_disabled":true}
                    }),
                )
                .await
            {
                Ok(_) => {}
                // Telegram can return 400 when a repeated click changes nothing.
                // Never create a duplicate panel in response to an old callback.
                Err(err) if matches!(err.downcast_ref(), Some(Rejected(400, _))) => return Ok(()),
                Err(err) => return Err(err),
            }
            message_id
        } else {
            self.message(id, &text, markup).await?
        };
        if matches!(cmd, "broadcast" | "addchannel" | "dotext" | "dolimit") {
            self.pending
                .put(pending, format!("{message_id}|{action}"), 600);
        } else {
            self.pending.remove(&pending);
        }
        Ok(())
    }
    async fn save(&self, id: i64, pending: &str, v: &str) -> Result<()> {
        let Some((panel, pending)) = pending.split_once('|') else {
            return Ok(());
        };
        let panel_id = panel.parse::<i64>().ok().filter(|id| *id > 0);
        let (action, k) = pending.split_once(':').unwrap_or((pending, ""));
        match action {
            "dotext" if definition(k).is_some_and(|d| valid_template(d, v)) => {
                let mut tx = self.db.begin().await?;
                for (key, value) in [(k, v), ("_help_template_v2", "1")] {
                    sqlx::query("INSERT INTO mediahub_texts(text_key,text_value,updated_by) VALUES ($1,$2,$3) ON CONFLICT(text_key) DO UPDATE SET text_value=$2,updated_by=$3,updated_at=now()").bind(key).bind(value).bind(id).execute(&mut *tx).await?;
                    if k != "help" {
                        break;
                    }
                }
                tx.commit().await?;
                self.messages.remove(k);
            }
            "dolimit"
                if limit(k).is_some_and(|l| {
                    v.parse::<i32>()
                        .is_ok_and(|x| (l.min_value..=l.max_value).contains(&x))
                }) =>
            {
                self.save_limits(id, &[k], v.parse()?).await?;
            }
            "broadcast" => {
                self.pending.remove(&format!("admin:{id}"));
                self.broadcast(id, v).await?;
                return Ok(());
            }
            "addchannel" => {
                let Some(v) = channel_ref(v) else {
                    self.say(
                        id,
                        "Kanal manzili noto‘g‘ri. Qayta kiriting yoki /cancel bosing.",
                    )
                    .await?;
                    return Ok(());
                };
                let Ok(chat) = self.tg("getChat", json!({"chat_id":v})).await else {
                    self.say(id, "Kanal topilmadi.").await?;
                    return Ok(());
                };
                let role = self
                    .tg("getChatMember", json!({"chat_id":v,"user_id":self.cfg.bot}))
                    .await
                    .unwrap_or_default();
                if !matches!(role["status"].as_str(), Some("administrator" | "creator")) {
                    self.say(id, "Botni kanalga admin qilib qo‘shing.").await?;
                    return Ok(());
                }
                let mut url = chat["invite_link"].as_str().map(String::from).or_else(|| {
                    chat["username"]
                        .as_str()
                        .map(|n| format!("https://t.me/{n}"))
                });
                if url.is_none() {
                    url = self
                        .tg("createChatInviteLink", json!({"chat_id":v}))
                        .await
                        .unwrap_or_default()["invite_link"]
                        .as_str()
                        .map(String::from)
                }
                if url.is_none() {
                    self.say(id, "Taklif havolasini yaratib bo‘lmadi.").await?;
                    return Ok(());
                }
                sqlx::query("INSERT INTO mediahub_force_sub_channels(chat_ref,title,invite_link,added_by) VALUES ($1,$2,$3,$4) ON CONFLICT(chat_ref) DO UPDATE SET title=$2,invite_link=$3").bind(v).bind(chat["title"].as_str()).bind(url).bind(id).execute(&self.db).await?;
            }
            _ => {
                self.say(id, "Qiymat noto‘g‘ri. Qayta kiriting yoki /cancel bosing.")
                    .await?;
                return Ok(());
            }
        }
        self.pending.remove(&format!("admin:{id}"));
        let target = match action {
            "dotext" => format!("edittext:{k}"),
            "dolimit" => format!("editlimit:{k}"),
            _ => "channels".into(),
        };
        self.panel(id, &target, panel_id).await
    }
    async fn broadcast(&self, id: i64, v: &str) -> Result<()> {
        let key = Uuid::new_v4();
        sqlx::query("INSERT INTO mediahub_broadcasts(broadcast_id,admin_id,text,total) SELECT $1,$2,$3,count(*)::int FROM mediahub_users WHERE NOT is_blocked").bind(key).bind(id).bind(v).execute(&self.db).await?;
        let (mut last, mut sent, mut failed) = (0i64, 0i32, 0i32);
        loop {
            let users:Vec<i64>=sqlx::query_scalar("SELECT user_id FROM mediahub_users WHERE NOT is_blocked AND user_id>$1 ORDER BY user_id LIMIT 100").bind(last).fetch_all(&self.db).await?;
            if users.is_empty() {
                break;
            }
            for u in users {
                last = u;
                let mut res = self.say(u, v).await;
                if let Some(&Rejected(429, wait)) =
                    res.as_ref().err().and_then(|e| e.downcast_ref())
                {
                    tokio::time::sleep(Duration::from_secs(wait.min(120))).await;
                    res = self.say(u, v).await
                }
                if let Err(e) = res {
                    failed += 1;
                    if matches!(e.downcast_ref(), Some(Rejected(403, _))) {
                        sqlx::query("UPDATE mediahub_users SET is_blocked=true WHERE user_id=$1")
                            .bind(u)
                            .execute(&self.db)
                            .await?;
                    }
                } else {
                    sent += 1
                }
                tokio::time::sleep(Duration::from_millis(50)).await;
            }
            sqlx::query("UPDATE mediahub_broadcasts SET sent=$2,failed=$3 WHERE broadcast_id=$1")
                .bind(key)
                .bind(sent)
                .bind(failed)
                .execute(&self.db)
                .await?;
        }
        sqlx::query("UPDATE mediahub_broadcasts SET finished_at=now() WHERE broadcast_id=$1")
            .bind(key)
            .execute(&self.db)
            .await?;
        self.say(id, &format!("Yuborildi — {sent}\nXato — {failed}"))
            .await?;
        Ok(())
    }

    pub async fn handle(&self, v: Value) -> Result<()> {
        let handler_started = std::time::Instant::now();
        let received = v["update_id"]
            .as_i64()
            .and_then(|id| self.arrivals.take(&id.to_string()));
        if let Some(q) = v.get("inline_query") {
            return self.inline_query(q).await;
        }
        let cb = v.get("callback_query");
        let m = cb.map(|c| &c["message"]).unwrap_or(&v["message"]);
        let from = &cb.unwrap_or(m)["from"];
        let Some(user) = from["id"].as_i64() else {
            return Ok(());
        };
        let Some(chat) = m["chat"]["id"].as_i64() else {
            return Ok(());
        };
        let private = self.cfg.private_admin(user, chat);
        let access = async {
            if user == chat {
                sqlx::query("INSERT INTO mediahub_users(user_id,username,first_name) VALUES ($1,$2,$3) ON CONFLICT(user_id) DO UPDATE SET last_seen_at=now(),username=$2,first_name=$3,is_blocked=false WHERE mediahub_users.last_seen_at<now()-interval '1 minute' OR mediahub_users.is_blocked").bind(user).bind(from["username"].as_str()).bind(from["first_name"].as_str()).execute(&self.db).await?;
            }
            self.subscribed(user, Some(chat)).await
        };
        if let Some(c) = cb {
            let answer = self.tg("answerCallbackQuery", json!({"callback_query_id":c["id"]}));
            let data = c["data"].as_str().unwrap_or("");
            let own_button = user == chat
                && m["from"]["id"] == self.cfg.bot
                && m["reply_markup"]["inline_keyboard"]
                    .as_array()
                    .is_some_and(|rows| {
                        rows.iter()
                            .filter_map(Value::as_array)
                            .flatten()
                            .any(|b| b["callback_data"] == data)
                    });
            if own_button
                && data.starts_with("retry:")
                && data.len() <= 64
                && m["date"].as_i64().is_some_and(|v| v > 0)
            {
                let key = format!("{user}:{data}");
                let wait = self.public_worker.retry_after();
                if wait > 0 || self.pending.get(&key).is_none() {
                    let text = if wait > 0 {
                        format!("{wait} soniyadan keyin qayta urinib ko‘ring.")
                    } else {
                        "Tugma eskirgan. Havolani qayta yuboring.".to_owned()
                    };
                    let _ = self
                        .tg(
                            "answerCallbackQuery",
                            json!({"callback_query_id":c["id"], "text":text}),
                        )
                        .await;
                    return Ok(());
                }
                let action = async {
                    // Atomically consume the user-bound URL once. Use the
                    // normal subscription, quota and queue path on every retry.
                    if access.await?
                        && let Some(url) = self.pending.take(&key)
                    {
                        self.submit(user, chat, None, &url, received).await?;
                        let _ = self.tg("editMessageReplyMarkup",
                            json!({"chat_id":chat,"message_id":m["message_id"],"reply_markup":{"inline_keyboard":[]}})).await;
                    }
                    Ok(())
                };
                return tokio::join!(biased; answer, action).1;
            }
            if own_button && (data.starts_with("music:") || data.starts_with("audio:")) {
                // Telegram's button acknowledgement is independent of access
                // checks. The latter must still complete before any work.
                let action = async {
                    if access.await? {
                        self.audio_action(user, data, m, received, handler_started)
                            .await?;
                    }
                    Ok(())
                };
                return tokio::join!(biased; answer, action).1;
            }
            let _ = answer.await;
        }
        if !access.await? {
            return Ok(());
        }
        if let Some(c) = cb {
            let data = c["data"].as_str().unwrap_or("");
            if data == "force_sub_check" {
                self.say(chat, &self.text("force_sub_confirmed").await)
                    .await?;
            } else if let Some(action) = data.strip_prefix("admin:")
                && private
            {
                if m["date"] == 0 {
                    return Ok(());
                }
                let Some(message_id) = m["message_id"].as_i64().filter(|id| *id > 0) else {
                    return Ok(());
                };
                return self.panel(user, action, Some(message_id)).await;
            }
            return Ok(());
        }
        let Some(raw) = m["text"].as_str().or_else(|| m["caption"].as_str()) else {
            return Ok(());
        };
        let input = raw.trim();
        let mut words = input.split_whitespace();
        let command = words.next().unwrap_or("");
        let cmd = if command.starts_with('/')
            && let Some((a, b)) = command.split_once('@')
        {
            if !b.eq_ignore_ascii_case(&self.username) {
                return Ok(());
            }
            a
        } else {
            command
        };
        if private {
            let key = format!("admin:{user}");
            if matches!(cmd, "/start" | "/help" | "/audio") {
                self.pending.remove(&key);
            }
            if matches!(cmd, "/admin" | "/stats" | "/channels" | "/story")
                || input == ADMIN
                || input == "🛠 Admin panel"
            {
                return self
                    .panel(
                        user,
                        match cmd {
                            "/stats" => "stats",
                            "/channels" => "channels",
                            _ => "home",
                        },
                        None,
                    )
                    .await;
            }
            if cmd == "/cancel" {
                self.pending.remove(&key);
                self.say(chat, "Bekor qilindi.").await?;
                return Ok(());
            }
            if !cmd.starts_with('/')
                && let Some(action) = self.pending.get(&key)
            {
                return self.save(user, &action, input).await;
            }
        }
        match cmd {
            "/start" => {
                if let Some(param) = words.next().filter(|s| s.starts_with("inline_"))
                    && chat == user
                {
                    if let Some(url) = self.pending.get(&format!("{user}:{param}")) {
                        return self.submit(user, chat, None, &url, received).await;
                    }
                    self.say(
                        chat,
                        &self
                            .text("inline_help")
                            .await
                            .replace("{bot_username}", &self.username),
                    )
                    .await?;
                } else {
                    let kb = if private {
                        json!({"keyboard":[[{"text":ADMIN}]],"resize_keyboard":true,"is_persistent":true})
                    } else {
                        Value::Null
                    };
                    self.message(chat, &self.text("start").await, kb).await?;
                }
            }
            "/help" => {
                let msg = self
                    .text("help")
                    .await
                    .replace(
                        "{requests_per_minute}",
                        &self.setting("requests_per_minute").await.to_string(),
                    )
                    .replace(
                        "{daily_download_limit}",
                        &self.setting("daily_download_limit").await.to_string(),
                    );
                self.say(chat, &msg).await?;
            }
            "/audio" => {
                self.say(
                    chat,
                    "Havolani yuboring va video ostidagi 🎧 Video audiosi tugmasini bosing.",
                )
                .await?;
            }
            _ => {
                return self
                    .submit(user, chat, m["message_id"].as_i64(), input, received)
                    .await;
            }
        }
        Ok(())
    }
    async fn submit(
        &self,
        user: i64,
        chat: i64,
        id: Option<i64>,
        text: &str,
        received: Option<std::time::Instant>,
    ) -> Result<()> {
        let urls = links(text);
        let n = urls.len() as i32;
        let valid: Vec<Source> = urls
            .into_iter()
            .flatten()
            .filter(|s| {
                !s.story()
                    || self.cfg.provider != "disabled"
                    || (self.cfg.private_admin(user, chat) && self.cfg.story_session)
            })
            .collect();
        if valid.len() as i32 != n || n == 0 {
            let msg = if n == 0 {
                self.text("invalid_link").await
            } else {
                format!(
                    "{} ta havola qabul qilinmadi. {}",
                    n - valid.len() as i32,
                    self.text("invalid_instagram_url").await
                )
            };
            self.say(chat, &msg).await?;
        }
        if valid.is_empty() {
            return Ok(());
        }
        if let Some(key) = self.rate(user, valid.len() as i32).await? {
            self.say(chat, &self.text(key).await).await?;
            return Ok(());
        }
        let source_id = if valid.len() as i32 == n { id } else { None };
        for src in valid {
            // Do not serialize an entire batch behind Telegram progress calls.
            // A slow item will post its own notice once a worker starts it.
            let status = if !src.story()
                && !self.cfg.progress_delay.is_zero()
                && (n > 1
                    || self.job_count.load(std::sync::atomic::Ordering::Relaxed) < self.cfg.workers)
            {
                0
            } else {
                // A missing progress ID must not discard later links.
                self.say(chat, &self.text("queued").await)
                    .await
                    .unwrap_or(0)
            };
            let j = Job {
                id: Uuid::new_v4(),
                claim: None,
                user,
                chat,
                status,
                source: src.link(),
                audio: false,
                interrupted: false,
            };
            if let Some(received) = received {
                self.arrivals.put(j.id.to_string(), received, 3600);
            }
            let key = match self.enqueue(&j, source_id, n).await {
                Ok(v) if v == "accepted" => continue,
                Ok(v) if v == "queue_full" => "queue_full",
                Ok(_) => "too_many_active",
                Err(e) => crate::db::admission_notice(&e),
            };
            self.arrivals.remove(&j.id.to_string());
            self.status_notice(chat, status, &self.text(key).await)
                .await;
        }
        Ok(())
    }
}

#[cfg(test)]
mod copy_tests {
    use super::*;

    #[test]
    fn all_default_texts_follow_the_template_contract() {
        let mut keys = std::collections::HashSet::new();
        for def in TEXTS.iter() {
            assert!(keys.insert(&def.key), "duplicate key {}", def.key);
            assert!(
                valid_template(def, &def.default),
                "invalid default {}",
                def.key
            );
        }
    }
}
