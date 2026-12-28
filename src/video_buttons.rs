use super::*;

impl App {
    fn share_key(&self, user: i64, src: &Source) -> String {
        // A message is accepted only from this bot, in the sender's own chat.
        // This digest associates its caption link with that chat. Instagram
        // still has to reauthorize the complete link for every single tap.
        hash(format!("share:v1:{}:{user}:{}", self.cfg.bot, src.link()))[..32].to_owned()
    }

    pub(crate) fn video_buttons(&self, user: i64, src: &Source, i: usize, audible: bool) -> Value {
        if !audible
            || src.story()
            || src.kind == "share"
            || i > 999
            || (src.scoped() && (src.code.len() != 39 || i != 0))
        {
            return Value::Null;
        }
        let mut keyboard = buttons(src, i, self.cfg.music);
        let Some(rows) = keyboard["inline_keyboard"].as_array_mut() else {
            return Value::Null;
        };
        if src.scoped() {
            let key = self.share_key(user, src);
            // Captions can be disabled by an administrator. Keep a bounded,
            // user-specific fallback only in RAM, never in public caches.
            self.link_buttons.put(key.clone(), src.clone(), 86400);
            for button in rows.iter_mut().filter_map(Value::as_array_mut).flatten() {
                if let Some(data) = button["callback_data"].as_str()
                    && let Some((prefix, _)) = data.split_once(&format!(":{}:", src.kind))
                {
                    button["callback_data"] = json!(format!("{prefix}:link:{key}"));
                }
            }
        }
        keyboard
    }

    pub(super) fn button_target(
        &self,
        user: i64,
        data: &str,
        message: &Value,
    ) -> Option<(bool, Source, usize)> {
        if data.len() > 64 {
            return None;
        }
        if let Some((prefix, key)) = data.split_once(":link:") {
            let action = match prefix {
                "music:find" => true,
                "audio:post" => false,
                _ => return None,
            };
            if key.len() != 32 || !key.bytes().all(|b| b.is_ascii_hexdigit()) {
                return None;
            }
            let valid =
                |s: &Source| s.scoped() && s.code.len() == 39 && self.share_key(user, s) == key;
            let src = self.link_buttons.get(key).filter(&valid).or_else(|| {
                message["caption_entities"]
                    .as_array()?
                    .iter()
                    .filter(|v| v["type"] == "text_link")
                    .filter_map(|v| Source::parse(v["url"].as_str()?).ok())
                    .find(valid)
            })?;
            return Some((action, src, 0));
        }
        parse_button(data).filter(|(_, s, _)| !s.scoped())
    }
}
