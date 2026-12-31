use crate::config::identifier;
use regex::Regex;
use serde_json::Value;
use std::{
    collections::HashSet,
    sync::LazyLock,
    time::{SystemTime, UNIX_EPOCH},
};
use url::Url;

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Problem {
    Invalid,
    Expired,
    Login,
    YoutubeSignIn,
    NotPublic,
    DirectChat,
    Age,
    Audience,
    Session,
    Private,
    Limited,
    StoryProvider,
    Missing,
    Unavailable,
    Size,
    Audio,
    Timeout,
    Tool,
}
impl Problem {
    pub fn message(self) -> &'static str {
        match self {
            Self::Invalid => "Instagram’dagi Reel, post yoki storis havolasini tekshiring.",
            Self::Expired => {
                "Storis topilmadi. Instagram’dagi havolani tekshiring yoki boshqa faol storisni yuboring."
            }
            Self::Age => {
                "Instagram bu videoni ko‘rish uchun yoshni tasdiqlashni so‘rayapti. Bot uni yuklay olmaydi."
            }
            Self::Audience => {
                "Instagram bu postni faqat ayrim foydalanuvchilarga ko‘rsatyapti. Agar post sizda ochilsa va «Yuklab olish» tugmasi mavjud bo‘lsa, faylni Instagram ilovasidan saqlang."
            }
            Self::Login => {
                "Instagram bu havola uchun hisobga kirishni so‘radi. Bot ochiq videolarni yuklay oladi."
            }
            Self::YoutubeSignIn => "YouTube botdan hisobga kirishni talab qildi.",
            Self::NotPublic => {
                "Instagram bu havolada videoni ko‘rsatmadi. Post sizda ochilsa, «Havolani nusxalash» orqali to‘liq havolani yuboring."
            }
            Self::DirectChat => "Bu maxsus ulashish havolasini botning shaxsiy chatiga yuboring.",
            Self::Session => "Bot Instagram’ga ulana olmadi. Keyinroq qayta urinib ko‘ring.",
            Self::Private => "Yopiq akkauntdagi kontentni yuklab bo‘lmaydi.",
            Self::StoryProvider => {
                "Storis xizmati vaqtincha javob bermayapti. Birozdan keyin qayta urinib ko‘ring."
            }
            Self::Limited => {
                "Instagram so‘rovlarni vaqtincha chekladi. Keyinroq qayta urinib ko‘ring."
            }
            Self::Missing => "Fayl topilmadi. Havolani Instagram’da ochib tekshiring.",
            Self::Unavailable => "Faylni ola olmadik. Birozdan keyin qayta urinib ko‘ring.",
            Self::Size => "Fayl bot yubora oladigan hajmdan katta.",
            Self::Audio => "Videoda audio topilmadi.",
            Self::Timeout => "Yuklash vaqti tugadi. Keyinroq urinib ko‘ring.",
            Self::Tool => "Bot hozir bu faylni tayyorlay olmayapti. Keyinroq qayta urinib ko‘ring.",
        }
    }
}
impl std::fmt::Display for Problem {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.message())
    }
}
impl std::error::Error for Problem {}
pub type Fetch<T> = Result<T, Problem>;
pub fn classify(s: &str) -> Problem {
    let s = s.to_lowercase();
    let has = |words: &[&str]| words.iter().any(|w| s.contains(w));
    if s.lines().any(|line| {
        line.contains("[youtube]")
            && line.contains("sign in to confirm")
            && line.contains("not a bot")
    }) {
        Problem::YoutubeSignIn
    } else if s.trim() == "429"
        || has(&[
            "http 429",
            "http error 429",
            "status code 429",
            "feedback_required",
            "too many requests",
            "please wait a few minutes",
        ])
    {
        // Concrete server feedback wins over the extractor's generic hints.
        Problem::Limited
    } else if s.contains("instagram sent an empty media response. check if this post is accessible")
    {
        // yt-dlp's generic advice mentions authentication, even when no
        // login requirement was established by the upstream response.
        Problem::NotPublic
    } else if has(&[
        "age-restricted",
        "age restricted",
        "age restriction",
        "age_restricted",
        "confirm your age",
        "verify your age",
        "restricted video",
        "minimum age",
        "years old",
        "age gate",
        "age_gate",
        "age limit",
        "age_limit",
        "must be 18",
        "over 18",
    ]) {
        Problem::Age
    } else if has(&[
        "isn't available to everyone",
        "can't be seen by certain audiences",
    ]) {
        Problem::Audience
    } else if has(&["private", "who follow this account"]) {
        Problem::Private
    } else if s.contains("redirected to the login page")
        && s.contains("you have exceeded the rate-limit for accessing posts anonymously")
    {
        // yt-dlp adds the second sentence on any login redirect, even a 200.
        Problem::Login
    } else if has(&["requested content is not available, rate-limit reached or login required"]) {
        // yt-dlp lists possible causes here. Try the independent anonymous metadata request.
        Problem::Unavailable
    } else if has(&["rate limit", "rate-limit"]) {
        Problem::Limited
    } else if has(&[
        "login_required",
        "login required",
        "sign in",
        "log in",
        "login page",
        "not logged in",
        "checkpoint_required",
        "challenge_required",
    ]) {
        Problem::Login
    } else if has(&["timed out", "timeout"]) {
        Problem::Timeout
    } else if has(&[
        "not found",
        "404",
        "empty media response",
        "no video",
        "not available",
        "does not exist",
    ]) {
        Problem::Missing
    } else {
        Problem::Unavailable
    }
}

#[derive(Debug, Clone, Eq, PartialEq, Hash)]
pub struct Source {
    pub kind: String,
    pub code: String,
    pub id: Option<String>,
}
impl Source {
    pub fn parse(raw: &str) -> Fetch<Self> {
        static LINK: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(r"(?i)^https?://(?:(?:www|m)\.)?(?:instagram\.com|instagr\.am)\.?/([^?#\s\\]+)(?:[?#][^\s]*)?$").unwrap()
        });
        let caps = LINK.captures(raw.trim()).ok_or(Problem::Invalid)?;
        let pieces: Vec<_> = caps[1]
            .strip_suffix('/')
            .unwrap_or(&caps[1])
            .split('/')
            .collect();
        let profile = |s: &str| {
            !s.is_empty()
                && s.len() <= 30
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'_')
                && !s.starts_with('.')
                && !s.ends_with('.')
                && !s.contains("..")
        };
        match pieces.as_slice() {
            ["share", code] if code.len() <= 40 && identifier(code) => Ok(Self {
                kind: "share".into(),
                code: (*code).into(),
                id: None,
            }),
            ["stories", user, rest @ ..]
                if profile(user) && !user.eq_ignore_ascii_case("highlights") =>
            {
                let id = match rest {
                    [] => None,
                    [id] if numeric(id) => Some(id.to_string()),
                    _ => return Err(Problem::Invalid),
                };
                Ok(Self {
                    kind: "stories".into(),
                    code: user.to_ascii_lowercase(),
                    id,
                })
            }
            [kind, code] => Self::post(kind, code),
            // A malformed share URL must never turn its last component into a post ID.
            [user, kind, code] if profile(user) && *user != "share" => Self::post(kind, code),
            _ => Err(Problem::Invalid),
        }
    }
    pub fn post(kind: &str, code: &str) -> Fetch<Self> {
        if !matches!(kind, "p" | "tv" | "reel" | "reels") || code.len() > 40 || !identifier(code) {
            return Err(Problem::Invalid);
        }
        Ok(Self {
            kind: if kind == "reels" { "reel" } else { kind }.into(),
            code: code.into(),
            id: None,
        })
    }
    pub fn story(&self) -> bool {
        self.kind == "stories"
    }
    pub fn scoped(&self) -> bool {
        matches!(self.kind.as_str(), "p" | "reel" | "tv") && self.code.len() > 28
    }
    pub fn link(&self) -> String {
        let mut s = format!("https://www.instagram.com/{}/{}/", self.kind, self.code);
        if let Some(id) = &self.id {
            s.push_str(id);
            s.push('/')
        }
        s
    }
    pub fn pk(&self) -> Option<u64> {
        self.code.bytes().try_fold(0u64, |pk, b| {
            let digit = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
                .iter()
                .position(|v| *v == b)?;
            pk.checked_mul(64)?.checked_add(digit as u64)
        })
    }
}
pub fn links(text: &str) -> Vec<Fetch<Source>> {
    static URL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?i)https?://[^\s<>"']+"#).unwrap());
    let mut seen = HashSet::new();
    URL.find_iter(text)
        .map(|m| {
            Source::parse(
                m.as_str()
                    .trim_end_matches(['.', ',', '!', ')', ']', '}', ':', ';', '?']),
            )
        })
        .filter(|s| s.as_ref().ok().is_none_or(|v| seen.insert(v.clone())))
        .collect()
}
pub fn numeric(s: &str) -> bool {
    !s.is_empty() && s.len() <= 24 && s.bytes().all(|b| b.is_ascii_digit())
}
pub fn scalar(v: &Value) -> String {
    if v.is_number() {
        v.to_string()
    } else {
        v.as_str().unwrap_or_default().to_owned()
    }
}
pub fn media_id(v: &Value) -> String {
    let id = scalar(v.get("pk").or_else(|| v.get("id")).unwrap_or(&Value::Null));
    // Native IDs may be <numeric media id>_<numeric owner id>. Underscores
    // in Instagram shortcodes such as aB_c are significant base64 digits.
    if let Some((pk, owner)) = id.split_once('_')
        && numeric(pk)
        && numeric(owner)
    {
        return pk.to_owned();
    }
    id
}
pub fn cdn(s: &str) -> bool {
    cdn_origin(s).is_some()
}
#[derive(PartialEq, Eq)]
pub enum Cdn {
    Instagram,
    StorySaver,
    InSnoop,
}
pub fn cdn_origin(s: &str) -> Option<Cdn> {
    if s.len() > 16384 {
        return None;
    }
    let u = Url::parse(s).ok()?;
    if u.scheme() != "https"
        || u.port().is_some()
        || !u.username().is_empty()
        || u.password().is_some()
    {
        return None;
    }
    match u.host_str()? {
        "cdn.storysaver.org" => Some(Cdn::StorySaver),
        "p-w.insnoop.com" => Some(Cdn::InSnoop),
        "cdninstagram.com" | "fbcdn.net" => Some(Cdn::Instagram),
        host if host.ends_with(".cdninstagram.com") || host.ends_with(".fbcdn.net") => {
            Some(Cdn::Instagram)
        }
        _ => None,
    }
}
#[derive(Clone)]
pub struct Item {
    pub url: String,
    pub alternatives: Vec<String>,
    pub thumb: Option<String>,
    pub video: bool,
    pub audible: Option<bool>,
    pub dimensions: Option<(u32, u32)>,
    pub mp4_bytes: Option<u64>,
    pub expires: Option<u64>,
    pub identity: String,
}
impl Item {
    pub fn kind(&self) -> &'static str {
        if self.video { "video" } else { "photo" }
    }
    pub fn valid(&self) -> bool {
        self.expires.is_none_or(|t| t > now())
    }
}
#[derive(Clone)]
pub struct Resolved {
    pub metadata_hit: bool,
    pub items: Vec<Item>,
    pub session: bool,
}
fn addr(v: &Value) -> Option<&str> {
    v.as_str().filter(|s| cdn(s))
}
fn area(v: &Value) -> u64 {
    v["width"]
        .as_u64()
        .unwrap_or(0)
        .saturating_mul(v["height"].as_u64().unwrap_or(0))
}
fn array(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn image(v: &Value) -> Option<String> {
    array(&v["image_versions2"]["candidates"])
        .iter()
        .chain(array(&v["thumbnails"]))
        .filter(|t| addr(&t["url"]).is_some())
        .max_by_key(|t| area(t))
        .and_then(|t| addr(&t["url"]))
        .or_else(|| addr(&v["display_url"]))
        .or_else(|| addr(&v["thumbnail"]))
        .map(str::to_owned)
}
fn progressive<'a>(info: &Value, url: &'a Value) -> Option<&'a str> {
    let url = addr(url)?;
    let path = url.split(['?', '#']).next()?.to_ascii_lowercase();
    if info["vcodec"] == "none"
        || info["ext"]
            .as_str()
            .is_some_and(|ext| !matches!(ext, "mp4" | "mov" | "m4v"))
        || info["protocol"]
            .as_str()
            .is_some_and(|p| !matches!(p, "http" | "https"))
        || info["format_id"]
            .as_str()
            .is_some_and(|id| id.starts_with("dash"))
        || !array(&info["fragments"]).is_empty()
        || [
            ".m3u8", ".mpd", ".jpg", ".jpeg", ".png", ".webp", ".m4a", ".webm",
        ]
        .iter()
        .any(|ext| path.ends_with(ext))
    {
        return None;
    }
    Some(url)
}

fn audio_hint(info: &Value) -> Option<bool> {
    info["has_audio"].as_bool().or_else(|| {
        info["acodec"]
            .as_str()
            .filter(|v| !v.is_empty())
            .map(|v| v != "none")
    })
}

pub fn item(v: &Value, kind: &str) -> Fetch<Item> {
    let thumb = image(v);
    let direct = progressive(v, &v["video_url"])
        .or_else(|| v["ext"].as_str().and_then(|_| progressive(v, &v["url"])));
    let mut options: Vec<_> = array(&v["video_versions"])
        .iter()
        .chain(array(&v["formats"]))
        .filter_map(|f| progressive(f, &f["url"]).map(|url| (f, url)))
        .chain(direct.map(|url| (v, url)))
        .collect();
    options.sort_by_cached_key(|(f, _)| {
        let rank = match audio_hint(f) {
            Some(true) => 2,
            None => 1,
            Some(false) => 0,
        };
        std::cmp::Reverse((rank, area(f)))
    });
    let video = !options.is_empty();
    let (url, audible) = if let Some(&(selected, url)) = options.first() {
        (
            url.to_owned(),
            audio_hint(selected).or_else(|| v["has_audio"].as_bool()),
        )
    } else {
        if matches!(kind, "reel" | "tv")
            || v["media_type"] == 2
            || v["is_video"] == true
            || v["video_url"].is_string()
            || !array(&v["video_versions"]).is_empty()
            || v["video_duration"].is_number()
            || v["duration"].as_f64().unwrap_or(0.) > 0.
            || array(&v["formats"])
                .iter()
                .any(|f| f["vcodec"].as_str().is_some_and(|c| c != "none"))
        {
            return Err(Problem::Missing);
        }
        let photo = thumb
            .clone()
            .or_else(|| {
                addr(&v["url"])
                    .filter(|_| {
                        v["vcodec"] == "none"
                            && matches!(v["ext"].as_str(), Some("jpg" | "jpeg" | "png" | "webp"))
                    })
                    .map(String::from)
            })
            .ok_or(Problem::Missing)?;
        (photo, None)
    };
    let mut seen = HashSet::new();
    Ok(Item {
        alternatives: options
            .into_iter()
            .skip(1)
            .map(|(_, u)| u)
            .filter(|u| *u != url && seen.insert(*u))
            .take(3)
            .map(str::to_owned)
            .collect(),
        url,
        thumb,
        video,
        audible,
        dimensions: None,
        mp4_bytes: None,
        expires: None,
        identity: media_id(v),
    })
}
pub fn post_items(v: &Value, src: &Source) -> Fetch<Vec<Item>> {
    if v["user"]["is_private"] == true || v["owner"]["is_private"] == true {
        return Err(Problem::Private);
    }
    if let Some(code) = v["code"].as_str().or(v["shortcode"].as_str())
        && code != src.code
    {
        return Err(Problem::Missing);
    }
    for list in [
        &v["carousel_media"],
        &v["entries"],
        &v["edge_sidecar_to_children"]["edges"],
    ] {
        if let Some(entries) = list.as_array() {
            if entries.is_empty() || entries.len() > 100 {
                return Err(Problem::Missing);
            }
            return entries
                .iter()
                .map(|e| item(e.get("node").unwrap_or(e), "p"))
                .collect();
        }
    }
    let mut single = item(v, &src.kind)?;
    // Only a matching shortcode can disambiguate e.g. 12345_67890 from
    // a pair of numeric IDs. Never weaken native pk or carousel checks.
    if v.get("pk").is_none()
        && let Some(id) = v["id"].as_str()
        && (id == src.code || (src.code.len() == 39 && id == &src.code[..11]))
    {
        single.identity = id.to_owned();
    }
    Ok(vec![single])
}

fn story_expiry(entry: &Value, src: &Source, time: u64) -> Option<u64> {
    if entry["user"]["username"]
        .as_str()
        .is_some_and(|u| !u.eq_ignore_ascii_case(&src.code))
        || entry["audience"] == "besties"
        || entry["is_besties_media"] == true
    {
        return None;
    }
    let stamp = |key: &str| {
        scalar(&entry[key])
            .parse::<u64>()
            .ok()
            .map(|v| if v > 10_000_000_000 { v / 1000 } else { v })
    };
    let taken = stamp("taken_at")
        .or_else(|| stamp("taken_at_raw"))
        .or_else(|| stamp("timestamp"))?;
    let expires = stamp("expiring_at")
        .unwrap_or(u64::MAX)
        .min(taken.saturating_add(86400));
    (expires > time && taken <= time.saturating_add(300)).then_some(expires)
}

pub fn story_items(data: &Value, src: &Source, time: u64) -> Fetch<Vec<Item>> {
    let profile = data
        .get("user_info")
        .or_else(|| data.get("user"))
        .ok_or(Problem::Missing)?;
    if !profile["username"]
        .as_str()
        .is_some_and(|s| s.eq_ignore_ascii_case(&src.code))
    {
        return Err(Problem::Missing);
    }
    if profile["is_private"] != false {
        return Err(Problem::Private);
    }
    let stories = data["stories"]
        .as_array()
        .or_else(|| data["items"].as_array())
        .filter(|a| a.len() <= 100)
        .ok_or(Problem::Unavailable)?;
    let mut result = Vec::new();
    let mut seen = HashSet::new();
    for s in stories {
        let id = media_id(s);
        if !numeric(&id) || src.id.as_ref().is_some_and(|i| *i != id) || seen.contains(&id) {
            continue;
        }
        let Some(expires) = story_expiry(s, src, time) else {
            continue;
        };
        let mut found = if data.get("user_info").is_some() {
            let Some(url) = s["source"]
                .as_str()
                .filter(|u| cdn_origin(u) == Some(Cdn::StorySaver))
            else {
                continue;
            };
            let video = match s["media_type"].as_str() {
                Some("image") => false,
                Some("video") => true,
                _ => continue,
            };
            Item {
                alternatives: vec![],
                url: url.into(),
                thumb: image(s),
                video,
                audible: None,
                dimensions: None,
                mp4_bytes: None,
                identity: id.clone(),
                expires: None,
            }
        } else {
            let Ok(media) = item(s, "stories") else {
                continue;
            };
            media
        };
        found.expires = Some(expires);
        seen.insert(id);
        result.push(found);
    }
    if result.is_empty() {
        Err(Problem::Expired)
    } else {
        Ok(result)
    }
}

pub fn insnoop_items(info: &Value, stories: &Value, src: &Source, time: u64) -> Fetch<Vec<Item>> {
    if !info["username"]
        .as_str()
        .is_some_and(|u| u.eq_ignore_ascii_case(&src.code))
    {
        return Err(Problem::Missing);
    }
    if info["is_private"] != false {
        return Err(Problem::Private);
    }
    let entries = stories
        .as_array()
        .filter(|v| v.len() <= 100)
        .ok_or(Problem::Unavailable)?;
    let mut items = Vec::new();
    let mut seen = HashSet::new();
    for entry in entries {
        let id = media_id(entry);
        if !id.is_empty() && !numeric(&id) {
            continue;
        }
        if src.id.as_ref().is_some_and(|wanted| *wanted != id) {
            continue;
        }
        let Some(expiry) = story_expiry(entry, src, time) else {
            continue;
        };
        let video = match entry["media_type"].as_i64() {
            Some(1) => false,
            Some(2) => true,
            _ => continue,
        };
        let field = if video { "video_url" } else { "image_url" };
        let Some(url) = entry[field].as_str().filter(|u| cdn(u)) else {
            continue;
        };
        if !id.is_empty() && !seen.insert(id.clone()) {
            continue;
        }
        items.push(Item {
            url: url.to_owned(),
            alternatives: vec![],
            thumb: None,
            video,
            audible: None,
            dimensions: None,
            mp4_bytes: None,
            expires: Some(expiry),
            identity: id,
        });
    }
    if items.is_empty() {
        Err(Problem::Expired)
    } else {
        Ok(items)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn mobile_story_and_tracking() {
        let v = links(
            "https://m.instagram.com/stories/Anna.2/123/?igsh=A https://instagram.com/stories/anna.2/123/ https://instagr.am/reels/aB-_/.",
        );
        assert_eq!(v.len(), 2);
        assert_eq!(
            v[0].as_ref().unwrap().link(),
            "https://www.instagram.com/stories/anna.2/123/"
        );
        assert_eq!(v[1].as_ref().unwrap().code, "aB-_");
        for bad in [
            "https://instagram.com:443/p/A",
            "https://instagram.com.evil/p/A",
            "https://instagram.com/stories/highlights/1",
            "https://evil@instagram.com/p/A",
            "https://instagram.com/stories/a/1/2",
        ] {
            assert!(Source::parse(bad).is_err())
        }
    }
    #[test]
    fn exact_story_does_not_substitute_another_slide() {
        let mut s = Source::parse("https://instagram.com/stories/Name/456").unwrap();
        let data = json!({"user":{"username":"name","is_private":false},"items":[{},{"pk":123,"taken_at":100000,"video_versions":[{"url":"https://a.cdninstagram.com/v"}]},{"id":"456_44","taken_at":100000,"image_versions2":{"candidates":[{"url":"https://a.fbcdn.net/p"}]}}]});
        let r = story_items(&data, &s, 100001).unwrap();
        assert_eq!(r.len(), 1);
        assert!(!r[0].video);
        assert!(matches!(
            story_items(&data, &s, 186400),
            Err(Problem::Expired)
        ));
        s.id = Some("45".into());
        assert!(story_items(&data, &s, 100001).is_err());
        s.id = None;
        assert_eq!(story_items(&data, &s, 100001).unwrap().len(), 2)
    }
    #[test]
    fn age_precedes_generic_login() {
        for text in [
            "ERROR: Restricted Video. Sign in",
            "login_required: confirm your age",
            "age-restricted video",
        ] {
            assert_eq!(classify(text), Problem::Age)
        }
        assert_eq!(
            classify("This content isn't available to everyone"),
            Problem::Audience
        );
    }
    #[test]
    fn never_send_reel_thumbnail_as_media() {
        assert!(item(&json!({"thumbnail":"https://x.fbcdn.net/p"}), "reel").is_err());
        let v=item(&json!({"formats":[{"url":"https://x.fbcdn.net/video","acodec":"none","width":1080,"height":1920},{"url":"https://x.fbcdn.net/mux","acodec":"aac","width":720,"height":1280}]}),"reel").unwrap();
        assert!(v.url.ends_with("/mux"))
    }
}
