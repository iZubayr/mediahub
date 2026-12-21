//! Public-story providers have different response formats but the same visibility contract.
use crate::media::{Fetch, Item, Problem, Source, insnoop_items, story_items};
use serde_json::{Value, json};

const NOW: u64 = 1_700_000_000;
#[derive(Clone, Copy)]
enum Feed {
    Instagram,
    StorySaver,
    InSnoop,
}
use Feed::*;

fn profile() -> Value {
    json!({"username":"PERSON", "is_private":false})
}

impl Feed {
    fn record(self, id: i64, video: bool) -> Value {
        let url = if video {
            "https://x.fbcdn.net/clip.mp4"
        } else {
            "https://x.cdninstagram.com/photo.jpg"
        };
        match self {
            Instagram => json!({"pk":id, "taken_at":NOW, "user":{"username":"Person"},
                (if video {"video_url"} else {"display_url"}):url}),
            StorySaver => json!({"id":format!("{id}_55"), "taken_at_raw":NOW.to_string(),
                "media_type":if video {"video"} else {"image"},
                "source":format!("https://cdn.storysaver.org/{id}")}),
            InSnoop => json!({"id":id.to_string(), "taken_at":NOW * 1000,
                "media_type": if video {2} else {1}, (if video {"video_url"} else {"image_url"}):url}),
        }
    }

    fn resolve(self, user: Value, rows: Value, wanted: &str) -> Fetch<Vec<Item>> {
        let source =
            Source::parse(&format!("https://instagram.com/stories/person/{wanted}")).unwrap();
        match self {
            Instagram => story_items(&json!({"user":user,"items":rows}), &source, NOW),
            StorySaver => story_items(&json!({"user_info":user,"stories":rows}), &source, NOW),
            InSnoop => insnoop_items(&user, &rows, &source, NOW),
        }
    }

    fn at(self, stamp: Value) -> Value {
        let mut row = self.record(111, false);
        row[if matches!(self, StorySaver) {
            "taken_at_raw"
        } else {
            "taken_at"
        }] = stamp;
        row
    }
}

fn filter_entry(feed: Feed, patch: Value) {
    let mut entry = feed.record(111, false);
    entry
        .as_object_mut()
        .unwrap()
        .extend(patch.as_object().unwrap().clone());
    let rows = json!([entry, feed.record(222, true)]);
    assert!(matches!(
        feed.resolve(profile(), rows.clone(), "111"),
        Err(Problem::Expired)
    ));
    let rest = feed.resolve(profile(), rows, "").unwrap();
    assert_eq!(rest.len(), 1);
    assert_eq!(rest[0].identity, "222");
}

fn stamp(feed: Feed, taken: Value, expected: Option<u64>) {
    let result = feed.resolve(profile(), json!([feed.at(taken)]), "111");
    if let Some(expiry) = expected {
        assert_eq!(result.unwrap()[0].expires, Some(expiry));
    } else {
        assert!(matches!(result, Err(Problem::Expired)));
    }
}

macro_rules! provider_contract {
    ($name:ident, $feed:ident) => {
        mod $name {
            use super::*;
            fn owner(info: Value, expected: Problem) {
                let result = $feed.resolve(info, json!([$feed.record(111,false)]), "111");
                assert_eq!(result.err(), Some(expected));
            }
            cases! { owner;
                different_profile(json!({"username":"Person_1","is_private":false}), Problem::Missing);
                missing_profile_name(json!({"is_private":false}), Problem::Missing);
                hidden_profile(json!({"username":"person","is_private":true}), Problem::Private);
                visibility_omitted(json!({"username":"person"}), Problem::Private);
                text_false_is_not_public(json!({"username":"person","is_private":"false"}), Problem::Private);
            }

            fn select(ids: &[(i64,bool)], wanted: &str, expected: &[(&str, bool)]) {
                let rows: Vec<_> = ids.iter().map(|&(id,video)| $feed.record(id,video)).collect();
                let items = $feed.resolve(profile(),json!(rows), wanted).unwrap();
                let summary: Vec<_> = items.iter().map(|v|(v.identity.as_str(),v.video)).collect();
                assert_eq!(summary, expected);
                assert!(items.iter().all(|v|v.expires==Some(NOW+86400)));
            }
            cases! { select;
                exact_photo(&[(111,false),(222,true)],"111",&[("111",false)]);
                exact_video(&[(111,false),(222,true)],"222",&[("222",true)]);
                preserve_order(&[(222,true),(111,false)],"",&[("222",true),("111",false)]);
                first_copy_wins(&[(111,true),(222,false),(111,false)],"",&[("111",true),("222",false)]);
                first_valid_copy(&[(111,false),(111,true)],"111",&[("111",false)]);
            }

            cases! { stamp;
                last_active_second($feed,json!(NOW-86399),Some(NOW+1));
                expired_now($feed,json!(NOW-86400),None);
                old_millisecond_clock($feed,json!((NOW-86401)*1000),None);
                milliseconds_with_fraction($feed,json!(NOW*1000+999),Some(NOW+86400));
                decimal_seconds($feed,json!("1699999999"),Some(NOW+86399));
                malformed_clock($feed,json!("yesterday"),None);
                timestamp_absent($feed,Value::Null,None);
                negative_time($feed,json!(-1),None);
                allowed_clock_skew($feed,json!(NOW+300),Some(NOW+86700));
                excessive_clock_skew($feed,json!(NOW+301),None);
                unreasonable_date($feed,json!(u64::MAX),None);
            }

            cases! { filter_entry;
                another_author($feed,json!({"user":{"username":"elsewhere"}}));
                close_friends_audience($feed,json!({"audience":"besties"}));
                close_friends_flag($feed,json!({"is_besties_media":true}));
                expired_by_provider($feed,json!({"expiring_at":NOW}));
                non_decimal_id($feed,json!({"pk":"one"}));
                id_too_long($feed,json!({"pk":"1234567890123456789012345"}));
            }

            #[test]
            fn missing_id_does_not_fall_back_to_profile() {
                let rows=json!([$feed.record(1,true),$feed.record(2,false)]);
                assert!(matches!($feed.resolve(profile(),rows,"11"),Err(Problem::Expired)));
            }
            #[test]
            fn shorter_lifetime_wins() {
                let mut row=$feed.record(111,true);
                row["expiring_at"]=json!((NOW+7)*1000);
                let result=$feed.resolve(profile(),json!([row]),"111").unwrap();
                assert_eq!(result[0].expires,Some(NOW+7));
            }
            #[test]
            fn long_lifetime_is_capped_at_one_day() {
                let mut row=$feed.record(111,true);
                row["expiring_at"]=json!(NOW+200000);
                let result=$feed.resolve(profile(),json!([row]),"111").unwrap();
                assert_eq!(result[0].expires,Some(NOW+86400));
            }
            #[test]
            fn bad_copy_does_not_hide_valid_copy() {
                let rows=json!([$feed.at(json!(0)), $feed.record(111,true)]);
                let items=$feed.resolve(profile(),rows,"111").unwrap();
                assert_eq!(items.len(),1);
                assert!(items[0].video);
            }
            #[test]
            fn metadata_bound_before_filtering() {
                let rows=json!(vec![$feed.record(111,false);101]);
                assert!(matches!($feed.resolve(profile(),rows,"111"),Err(Problem::Unavailable)));
            }
            #[test]
            fn empty_list_has_no_active_stories() {
                assert!(matches!($feed.resolve(profile(),json!([]),""),Err(Problem::Expired)));
            }
            #[test]
            fn invalid_payload_is_not_an_empty_list() {
                assert!(matches!($feed.resolve(profile(),json!({"error":1}),""),Err(Problem::Unavailable)));
            }
        }
    }
}

provider_contract!(instagram, Instagram);
provider_contract!(storysaver, StorySaver);
provider_contract!(insnoop, InSnoop);

cases! { filter_entry;
    storysaver_foreign_cdn(StorySaver,json!({"source":"https://x.fbcdn.net/photo"}));
    storysaver_wrong_domain(StorySaver,json!({"source":"https://cdn.storysaver.org.evil.test/file"}));
    storysaver_credentials(StorySaver,json!({"source":"https://secret@cdn.storysaver.org/file"}));
    storysaver_non_tls(StorySaver,json!({"source":"http://cdn.storysaver.org/file"}));
    storysaver_unknown_type(StorySaver,json!({"media_type":"unknown"}));
    insnoop_photo_not_video(InSnoop,json!({"media_type":2}));
    insnoop_no_image(InSnoop,json!({"image_url":null}));
    insnoop_wrong_domain(InSnoop,json!({"image_url":"https://p-w.insnoop.com.invalid/photo"}));
    insnoop_unknown_type(InSnoop,json!({"media_type":9}));
    instagram_unusable_cover(Instagram,json!({"display_url":"https://example.com/image"}));
    instagram_video_without_track(Instagram,json!({"media_type":2}));
}
