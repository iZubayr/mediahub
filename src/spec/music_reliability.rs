use super::*;

#[test]
fn useful_sample_windows_for_short_and_long_reels() {
    assert!(retry_offsets(Some(9.)).is_empty());
    assert_eq!(retry_offsets(Some(17.4)), vec![5]);
    assert_eq!(retry_offsets(Some(24.73)), vec![12, 6]);
    assert_eq!(retry_offsets(Some(120.)), vec![12, 80]);
    assert_eq!(retry_offsets(None), vec![12]);
}

#[tokio::test]
async fn signed_reel_controls_are_private_and_survive_restart() {
    let app = crate::regressions::app();
    let other = crate::regressions::app();
    let src = Source::post("reel", &format!("DbA_XYZ9876{}", "x".repeat(28))).unwrap();
    let keyboard = app.video_buttons(41, &src, 0, true);
    assert!(!keyboard.to_string().contains(&src.code));
    let message = json!({"caption_entities":[{"type":"text_link","url":src.link()}]});
    let rows = keyboard["inline_keyboard"].as_array().unwrap();
    let keys: Vec<_> = rows.iter().flat_map(|r| r.as_array().unwrap()).collect();
    assert_eq!(keys.len(), 2);
    for key in keys {
        let data = key["callback_data"].as_str().unwrap();
        assert!(data.len() <= 64);
        assert!(app.button_target(42, data, &message).is_none());
        assert!(other.button_target(41, data, &Value::Null).is_none());
        for (service, m) in [(&app, &Value::Null), (&other, &message)] {
            let (kind, found, i) = service.button_target(41, data, m).unwrap();
            assert_eq!(found, src);
            assert_eq!(i, 0);
            assert_eq!(kind, data.starts_with("music:find:"));
        }
    }
    assert!(
        app.button_target(41, &format!("music:find:reel:{}:0", src.code), &message)
            .is_none()
    );
    assert!(
        other
            .button_target(41, "audio:post:link:abc", &message)
            .is_none()
    );
}
#[tokio::test]
async fn only_audio_controls_for_audible_video() {
    let app = crate::regressions::app();
    let src = Source::post("p", "X03").unwrap();
    assert!(app.video_buttons(41, &src, 5, false).is_null());
    let keyboard = app.video_buttons(41, &src, 5, true);
    assert!(!keyboard.to_string().contains("audio:file"));
    let (_, s, i) = app
        .button_target(41, "audio:post:p:X03:5", &Value::Null)
        .unwrap();
    assert_eq!(s, src);
    assert_eq!(i, 5);
    assert!(
        app.button_target(41, "audio:file:p:X03:5", &Value::Null)
            .is_none()
    );
}
#[test]
fn youtube_refusal_does_not_erase_a_successful_match() {
    let refusal = classify("ERROR: [youtube] Sign in to confirm you’re not a bot.");
    assert_eq!(refusal, Problem::Login);
    assert!(provider_blocked(&anyhow::Error::new(refusal)));
    assert!(provider_blocked(&anyhow::Error::new(Problem::Limited)));
    assert!(!provider_blocked(&anyhow::Error::new(Problem::Missing)));
    let link = listen_link(Some("aBc_1234-fG"), "Ab & cd", "Foo?");
    assert_eq!(link, "https://www.youtube.com/watch?v=aBc_1234-fG");
    let query = listen_link(Some("invalid?token"), "Kel & Bil", "A+B");
    let url = url::Url::parse(&query).unwrap();
    assert_eq!(url.host_str(), Some("www.youtube.com"));
    assert_eq!(url.query_pairs().next().unwrap().1, "A+B - Kel & Bil");
}
