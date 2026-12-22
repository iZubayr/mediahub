//! Bounded cache, isolation between bot instances, and single-flight behaviour.
use crate::{
    media::{Source, item},
    regressions::app,
    state::{Cache, Locks},
};
use serde_json::json;
use std::sync::Arc;

#[test]
fn zero_capacity_disables_storage() {
    let c = Cache::new(0);
    c.put("x".into(), 42, 60);
    assert_eq!(c.get("x"), None);
}
#[test]
fn refresh_at_capacity_keeps_other_entries() {
    let c = Cache::new(2);
    c.put("stable".into(), 1, 30);
    c.put("refresh".into(), 2, 100);
    c.put("refresh".into(), 3, 120);
    assert_eq!(c.get("stable"), Some(1));
    assert_eq!(c.get("refresh"), Some(3));
}
#[test]
fn disabled_write_does_not_displace_active_key() {
    let c = Cache::new(1);
    c.put("stable".into(), 1, 60);
    c.put("expired".into(), 2, 0);
    assert_eq!(c.get("stable"), Some(1));
    assert_eq!(c.get("expired"), None);
}
#[test]
fn zero_ttl_clears_previous_value() {
    let c = Cache::new(1);
    c.put("title".into(), 1, 60);
    c.put("title".into(), 2, 0);
    assert_eq!(c.get("title"), None);
}
#[test]
fn evicts_earliest_expiry() {
    let c = Cache::new(2);
    c.put("long".into(), 1, 180);
    c.put("short".into(), 2, 30);
    c.put("new".into(), 3, 60);
    assert_eq!(c.get("short"), None);
    assert_eq!(c.get("long"), Some(1));
    assert_eq!(c.get("new"), Some(3));
}
#[test]
fn clones_do_not_mutate_cached_result() {
    let c = Cache::new(2);
    c.put("items".into(), vec![1, 2], 60);
    c.get("items").unwrap().clear();
    assert_eq!(c.get("items").unwrap(), [1, 2]);
}
#[test]
fn invalidating_one_key_preserves_siblings() {
    let c = Cache::new(2);
    c.put("a".into(), 1, 60);
    c.put("b".into(), 2, 60);
    c.remove("a");
    assert_eq!(c.get("a"), None);
    assert_eq!(c.get("b"), Some(2));
}
#[tokio::test]
async fn lock_waiter_cancellation_does_not_block_next_request() {
    let locks = Locks::default();
    let first = locks.lock_for("post");
    let guard = first.lock().await;
    let mut second = Box::pin(locks.lock_for("post").lock_owned());
    assert!(futures_util::poll!(&mut second).is_pending());
    drop(second);
    drop(guard);
    assert!(locks.lock_for("post").try_lock().is_ok());
}
#[tokio::test]
async fn independent_users_do_not_block_each_other() {
    let locks = Locks::default();
    let _guard = locks.lock_for("chat:1").lock_owned().await;
    assert!(locks.lock_for("chat:2").try_lock().is_ok());
    assert!(locks.lock_for("chat:1").try_lock().is_err());
}
#[tokio::test]
async fn simultaneous_misses_trigger_one_loader() {
    let a = app();
    let calls = Arc::new(std::sync::atomic::AtomicUsize::new(0));
    let readers = (0..16).map(|_| {
        let a = a.clone();
        let calls = calls.clone();
        async move {
            let _guard = a.resolving.lock_for("url").lock_owned().await;
            if a.messages.get("url").is_none() {
                calls.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                tokio::task::yield_now().await;
                a.messages.put("url".into(), "ready".into(), 20);
            }
            assert_eq!(a.messages.get("url").as_deref(), Some("ready"));
        }
    });
    futures_util::future::join_all(readers).await;
    assert_eq!(calls.load(std::sync::atomic::Ordering::Relaxed), 1);
}

async fn key_pair(left: &str, right: &str, equal: bool) {
    let a = app();
    let it = item(&json!({"pk":41,"video_url":"https://x.fbcdn.net/a"}), "p").unwrap();
    let key = |path: &str| a.cache_key(&Source::parse(path).unwrap(), &it);
    let hash = key(left);
    assert_eq!(hash == key(right), equal);
    assert_eq!(hash.len(), 64);
    assert!(hash.bytes().all(|n| n.is_ascii_hexdigit()));
}

const POST: &str = "https://instagram.com/p/Ab/";
const STORY: &str = "https://instagram.com/stories/u/41/";
async_cases! {key_pair;
    ignore_tracking(POST,"https://instagram.com/p/Ab?igsh=SECRET",true);
    ignore_author_prefix(POST,"https://instagram.com/person/p/Ab/",true);
    normalized_mobile(POST,"http://m.instagram.com/p/Ab",true);
    different_post(POST,"https://instagram.com/p/ab/",false);
    different_media_kind(POST,"https://instagram.com/reel/Ab",false);
    exact_story_case(STORY,"https://instagram.com/stories/U/41",true);
    different_story_id(STORY,"https://instagram.com/stories/u/42/",false);
    different_story_owner(STORY,"https://instagram.com/stories/v/41",false);
    profile_and_exact_story(STORY,"https://instagram.com/stories/u/",false);
}

#[tokio::test]
async fn telegram_file_ids_are_bot_scoped() {
    let a = app();
    let mut b = app();
    Arc::get_mut(&mut b.0).unwrap().cfg.bot += 1;
    let s = Source::parse(POST).unwrap();
    let it = item(&json!({"thumbnail":"https://x.fbcdn.net/a"}), "p").unwrap();
    assert_ne!(a.cache_key(&s, &it), b.cache_key(&s, &it));
}
#[tokio::test]
async fn provider_change_isolates_story_entry() {
    let a = app();
    let mut b = app();
    Arc::get_mut(&mut b.0).unwrap().cfg.provider = "instagram".into();
    let s = Source::parse(STORY).unwrap();
    let it = item(
        &json!({"id":41,"display_url":"https://x.fbcdn.net/a"}),
        "stories",
    )
    .unwrap();
    assert_ne!(a.cache_key(&s, &it), b.cache_key(&s, &it));
}
#[tokio::test]
async fn known_dimensions_replace_legacy_entry() {
    let a = app();
    let s = Source::parse(POST).unwrap();
    let mut it = item(&json!({"video_url":"https://x.fbcdn.net/a"}), "p").unwrap();
    let old = a.cache_key(&s, &it);
    it.dimensions = Some((720, 1280));
    assert_ne!(old, a.cache_key(&s, &it));
}
#[tokio::test]
async fn signed_cdn_query_does_not_change_file_identity() {
    let a = app();
    let s = Source::parse(POST).unwrap();
    let mut it = item(&json!({"video_url":"https://x.fbcdn.net/a"}), "p").unwrap();
    let old = a.cache_key(&s, &it);
    it.url.push_str("?sig=second");
    assert_eq!(old, a.cache_key(&s, &it));
}

#[tokio::test]
async fn validated_headers_require_matching_resource_and_fresh_public_metadata() {
    let mut a = app();
    let src = Source::post("p", "B7").unwrap();
    let alias = Source::post("reel", "B7").unwrap();
    let mut it = item(
        &json!({"id":"B7","video_url":"https://x.fbcdn.net/test.mp4?sig=first"}),
        "p",
    )
    .unwrap();
    let bare = it.clone();
    it.dimensions = Some((720, 1280));
    it.mp4_bytes = Some(700_000);
    it.audible = Some(true);
    a.remember_header(&src, &it, 0);
    assert!(!a.reuse_header(&src, &mut bare.clone()));
    a.remember_header(&src, &it, 60);
    let mut matched = bare.clone();
    assert!(a.reuse_header(&alias, &mut matched));
    assert_eq!(matched.dimensions, it.dimensions);
    assert_eq!(matched.audible, it.audible);
    assert_eq!(matched.mp4_bytes, it.mp4_bytes);
    let mut changed = bare.clone();
    changed.url.push_str("&new=1");
    assert!(!a.reuse_header(&src, &mut changed));
    changed = bare.clone();
    changed.identity = "other".into();
    assert!(!a.reuse_header(&src, &mut changed));
    changed = bare.clone();
    changed.audible = Some(false);
    assert!(!a.reuse_header(&src, &mut changed));
    assert!(!a.reuse_header(&Source::parse(STORY).unwrap(), &mut bare.clone()));
    Arc::get_mut(&mut a.0).unwrap().cfg.resolve_ttl = 0;
    assert!(!a.reuse_header(&src, &mut bare.clone()));
}
#[tokio::test]
async fn only_verified_audio_can_skip_rendition_checks_on_a_fresh_public_lookup() {
    let a = app();
    let src = Source::post("reel", "B7").unwrap();
    let mut it = item(
        &json!({"id":"B7","video_url":"https://x.fbcdn.net/a.mp4"}),
        "reel",
    )
    .unwrap();
    it.dimensions = Some((720, 1280));
    it.mp4_bytes = Some(8_063_294);
    it.audible = Some(true);
    let checked = a.cache_key(&src, &it);
    for audible in [None, Some(false)] {
        it.audible = audible;
        assert_ne!(
            checked,
            a.cache_key(&src, &it),
            "an unverified or muted file cannot stand in for a verified one"
        );
    }
    it.audible = Some(true);
    it.mp4_bytes = None;
    assert_ne!(checked, a.cache_key(&src, &it));
    it.mp4_bytes = Some(0);
    assert_ne!(checked, a.cache_key(&src, &it));
    it.mp4_bytes = Some(a.cfg.size + 1);
    assert_ne!(checked, a.cache_key(&src, &it));
}

#[tokio::test]
async fn distinct_story_slides_do_not_collide() {
    let a = app();
    let s = Source::parse("https://instagram.com/stories/u/").unwrap();
    let mut it = item(
        &json!({"id":41,"display_url":"https://x.fbcdn.net/a"}),
        "stories",
    )
    .unwrap();
    let old = a.cache_key(&s, &it);
    it.identity = "42".into();
    assert_ne!(old, a.cache_key(&s, &it));
}
