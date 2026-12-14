FROM rust:1.100-bookworm AS build
WORKDIR /work
COPY Cargo.toml Cargo.lock ./
COPY assets ./assets
COPY src ./src
ARG MEDIAHUB_REVISION=docker
RUN MEDIAHUB_REVISION=$MEDIAHUB_REVISION cargo build --release --locked

FROM rust:1.100-bookworm AS tools
COPY install-yt-dlp.sh /tmp/
RUN --mount=type=bind,source=.,target=/source \
    YT_DLP_LOCAL_DIR=/source/bin bash /tmp/install-yt-dlp.sh /tools

FROM mwader/static-ffmpeg:7.1.1 AS ffmpeg
FROM debian:bookworm-slim
WORKDIR /opt/mediahub
COPY --from=tools /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /work/target/release/mediahub /usr/local/bin/mediahub
COPY --from=tools /tools/yt-dlp /usr/local/bin/yt-dlp
COPY --from=ffmpeg /ffmpeg /usr/local/bin/ffmpeg
COPY --from=ffmpeg /ffprobe /usr/local/bin/ffprobe
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["mediahub"]
CMD ["serve"]
