//! Each row is a separate libtest case, filterable by its scenario name.
//! Keep inputs and expectations together. No build script or external generator.
macro_rules! cases {
    ($check:ident; $($name:ident($($args:expr),* $(,)?);)+) => {
        $(
            #[test]
            fn $name() {
                $check($($args),*);
            }
        )+
    };
}

macro_rules! async_cases {
    ($check:ident; $($name:ident($($args:expr),* $(,)?);)+) => {
        $(
            #[tokio::test]
            async fn $name() {
                $check($($args),*).await;
            }
        )+
    };
}

mod access;
mod cache;
mod links;
mod posts;
mod stories;
mod webhook;
