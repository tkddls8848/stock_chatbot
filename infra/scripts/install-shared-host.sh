#!/usr/bin/env bash
# 공유 호스트 stock-chatbot-paseo-tokyo 에 stock_chatbot 런타임을 설치한다.
#
# 두 저장소의 경계: 호스트 저장소 remote_coding 은 AWS 환경(인스턴스·고정 IP·공인
# 방화벽·스냅샷·Paseo·Tailscale·OS 계정)만 만든다. 그 위에 서비스를 심는 일 —
# 체크아웃·venv·유닛·cron·점검 — 은 전부 이 저장소 infra/ 가 한다(infra/host-contract.md).
#
# 체크아웃은 먼저 $APP_DIR 에 있어야 한다(최초 clone 은 host-contract.md, 갱신은 deploy.sh).
# 이 스크립트는 venv·의존성, systemd 유닛 전부, 백업 cron 을 깐다. 계정은 만들지
# 않는다 — 호스트가 만든 ubuntu 를 쓴다. 처음 설치할 때는 서비스를 시작하지 않는다.

. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_root
assert_backup_before_snapshot

id "$APP_USER" >/dev/null 2>&1 || die "$APP_USER 계정이 없다. 호스트 환경 구축이 먼저다."
test -d "$APP_DIR/.git" || die "$APP_DIR 체크아웃이 없다. host-contract.md 대로 clone 한다."
test -d "$APP_DIR/services/telegram_bot" || die "체크아웃에 services/telegram_bot 이 없다."
test -d "$APP_DIR/services/web" || die "체크아웃에 services/web 이 없다."
test -f "$APP_DIR/requirements.txt" || die "requirements.txt 가 없다."
test -f "$APP_DIR/.env" || die "$APP_DIR/.env 가 없다."

chown -R "$APP_USER:$APP_GROUP" "$APP_DIR"
chmod 0750 "$APP_DIR"
chmod 0600 "$APP_DIR/.env"

apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv python3-pip

# 공식 x64 배포본과 같은 릴리스의 체크섬을 함께 검증한다.
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl xz-utils \
  libxi6 libxkbcommon0 libxrender1 libgl1 libsm6 libxxf86vm1 libxfixes3 libegl1
if [ -x /opt/blender-5.2.1/blender ] && \
   /opt/blender-5.2.1/blender --version | head -n 1 | grep -qx 'Blender 5.2.1 LTS'; then
  ok "Blender 5.2.1 LTS 이미 설치됨"
else
  [ "$(uname -m)" = x86_64 ] || die "Blender 배포본은 x86_64 호스트용이다."
  (
    blender_download="$(mktemp -d)"
    trap 'rm -rf "$blender_download"' EXIT
    cd "$blender_download"
    blender_release=https://download.blender.org/release/Blender5.2
    curl --fail --location --retry 3 -O "$blender_release/blender-5.2.1-linux-x64.tar.xz"
    curl --fail --location --retry 3 -O "$blender_release/blender-5.2.1.sha256"
    awk '$2 == "blender-5.2.1-linux-x64.tar.xz" {print}' blender-5.2.1.sha256 > linux.sha256
    test "$(wc -l < linux.sha256)" -eq 1
    sha256sum --check --strict linux.sha256
    tar -xJf blender-5.2.1-linux-x64.tar.xz
    install -d /opt/blender-5.2.1
    cp -a blender-5.2.1-linux-x64/. /opt/blender-5.2.1/
  )
fi
ln -sfn /opt/blender-5.2.1/blender /usr/local/bin/blender

if [ ! -x "$APP_DIR/venv/bin/python" ]; then
  sudo -u "$APP_USER" python3 -m venv "$APP_DIR/venv"
fi
sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install -q --upgrade pip
# requirements.lock.txt 는 옛 서버의 실제 패키지 버전을 담아 온 미추적 파일이다.
# 있으면 그것을 따른다 — requirements.txt 에 패키지를 추가하면 여기에도 반영해야 한다.
if [ -f "$APP_DIR/requirements.lock.txt" ]; then
  sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/requirements.lock.txt"
else
  sudo -u "$APP_USER" "$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"
fi

# 사전선별 임베딩 모델(bge-m3 ONNX int8). 데이터가 아니라 백업하지 않으므로 storage/ 밖에 둔다.
# revision과 sha256을 고정한다 — 같은 이름으로 다른 파일이 올라와도 조용히 바뀌지 않는다.
EMBED_MODEL_DIR="$APP_DIR/models/bge-m3"
EMBED_MODEL_URL="https://huggingface.co/Xenova/bge-m3/resolve/4de13258303883538bd53b696b452bf8099f0858"
embed_sums="0826f8c1ab9edf1801db86c61919d4d108e8bfc0b809ec823ad366882ff0b77d  model.onnx
6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790  tokenizer.json"
if ! (cd "$EMBED_MODEL_DIR" 2>/dev/null && echo "$embed_sums" | sha256sum --check --status --strict); then
  sudo -u "$APP_USER" install -d -m 0750 "$APP_DIR/models" "$EMBED_MODEL_DIR"
  embed_download="$(sudo -u "$APP_USER" mktemp -d "$APP_DIR/models/.download.XXXXXX")"
  sudo -u "$APP_USER" curl --fail --location --retry 3 -sS -o "$embed_download/model.onnx" "$EMBED_MODEL_URL/onnx/model_quantized.onnx"
  sudo -u "$APP_USER" curl --fail --location --retry 3 -sS -o "$embed_download/tokenizer.json" "$EMBED_MODEL_URL/tokenizer.json"
  (cd "$embed_download" && echo "$embed_sums" | sha256sum --check --strict) || die "임베딩 모델 sha256 불일치"
  sudo -u "$APP_USER" mv -f "$embed_download/model.onnx" "$embed_download/tokenizer.json" "$EMBED_MODEL_DIR/"
  rmdir "$embed_download"
  ok "임베딩 모델 설치(bge-m3 int8)"
fi

# 최초 설치와 재설치를 구분한다. 재설치는 이미 켜 둔 서비스를 끄지 않는다.
if [ -f /etc/systemd/system/stock-chatbot.service ]; then
  FIRST_INSTALL=0
else
  FIRST_INSTALL=1
fi

for unit in \
  stock-chatbot.service \
  stock-chatbot-web.service \
  stock-chatbot-polymarket-refresh.service \
  stock-chatbot-polymarket-refresh.timer \
  stock-chatbot-polymarket-brief.service \
  stock-chatbot-polymarket-trending.service \
  stock-chatbot-polymarket-annotate.service \
  stock-chatbot-newsletter.service \
  stock-chatbot-newsletter.timer \
  stock-chatbot-prefilter-embed.service \
  stock-chatbot-prefilter-embed.timer \
  polymarket-shorts.service \
  polymarket-shorts.timer; do
  install -o root -g root -m 0644 "$INFRA_DIR/systemd/$unit" "/etc/systemd/system/$unit"
done

# 백업 cron 은 시각·보관 기간·경로가 lib.sh 한 곳에서만 나오도록 렌더링한다.
# 손으로 적으면 자동 스냅샷 시각과 갈라져도 아무도 알아채지 못한다.
install -d -o "$APP_USER" -g "$APP_GROUP" -m 0750 "$BACKUP_DIR"
cron_rendered="$(mktemp)"
trap 'rm -f "$cron_rendered"' EXIT
sed \
  -e "s|__BACKUP_HOUR__|$BACKUP_HOUR_UTC|g" \
  -e "s|__SNAPSHOT_TIME__|$AUTO_SNAPSHOT_TIME_UTC|g" \
  -e "s|__APP_USER__|$APP_USER|g" \
  -e "s|__APP_DIR__|$APP_DIR|g" \
  -e "s|__BACKUP_DIR__|$BACKUP_DIR|g" \
  -e "s|__RETENTION_DAYS__|$BACKUP_RETENTION_DAYS|g" \
  "$INFRA_DIR/systemd/stock-chatbot-backup.cron.tmpl" > "$cron_rendered"
install -o root -g root -m 0644 "$cron_rendered" /etc/cron.d/stock-chatbot-backup

systemctl daemon-reload
if [ "$FIRST_INSTALL" = 1 ]; then
  systemctl disable stock-chatbot.service stock-chatbot-web.service \
    stock-chatbot-polymarket-refresh.timer >/dev/null 2>&1 || true
fi

# 쇼츠는 하루 한 편이다(timer 20:00 한국 시간, 같은 날 두 번째 실행은 already_produced로
# 끝난다). 쇼츠 자기 venv와 루트 .env가 갖춰졌을 때만 켠다 — 없으면 매일 실패만 쌓인다.
if [ -x "$APP_DIR/shorts/.venv/bin/python" ] && [ -f "$APP_DIR/.env" ]; then
  sudo -u "$APP_USER" "$APP_DIR/shorts/.venv/bin/pip" install -q -e "$APP_DIR/shorts"
  systemctl enable --now polymarket-shorts.timer >/dev/null
  ok "쇼츠 timer 켜짐(하루 한 편)"
else
  warn "쇼츠 venv(shorts/.venv) 또는 .env 가 없어 쇼츠 timer 를 켜지 않았다."
fi

# 뉴스레터는 구독자가 없으면 조용히 끝나고, 구독자가 있는데 SMTP 설정이 비면 실패로 드러난다.
# 그래서 설정 여부와 무관하게 켠다 — 설정이 비면 구독 API가 503이라 구독자가 생기지 않는다.
systemctl enable --now stock-chatbot-newsletter.timer >/dev/null
ok "뉴스레터 timer 켜짐(매일 08:30 한국 시간)"

# 사전선별 임베딩은 매시간 one-shot이다. 크레딧 잔고·가용 메모리가 모자라면 모델을 올리지 않고 끝나므로
# 조건과 무관하게 켠다. 봇이 처음 배포되면 잔고 하한 추정이 30%에 닿는 약 7시간 뒤부터 실제로 돈다.
systemctl enable --now stock-chatbot-prefilter-embed.timer >/dev/null
ok "사전선별 임베딩 timer 켜짐(매시간 25분)"

# 프로세스마다 자기 설정을 따로 읽는다. 한쪽이 깨져도 다른 쪽은 뜨지만,
# 설치 직후에는 둘 다 import되는지 확인한다.
sudo -u "$APP_USER" "$APP_DIR/venv/bin/python" -c \
  "import sys; sys.path.insert(0, '$APP_DIR'); import services.telegram_bot.main, services.web.server"

if [ "$FIRST_INSTALL" = 1 ]; then
  ok "런타임 설치 완료. 전환 시에만 서비스를 enable --now 한다."
else
  ok "재설치 완료. 실행 중인 서비스는 restart 해야 새 유닛·코드가 적용된다(deploy.sh 가 한다)."
fi
