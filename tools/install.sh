#!/bin/bash
# 숏폼 자동 편집 도구 설치 (Apple Silicon 맥)
#   curl -fsSL https://jhlee-class.github.io/prompter/tools/install.sh | bash
# 설치 위치: ~/.local/bin, ~/.local/share/shortform-edit, 모델은 ~/.cache/huggingface (약 3GB)
# 자동 편집: iCloud Drive › 숏폼 편집 › 넣기 에 영상을 넣으면 1분 안에 › 완성 에 편집본이 생김
set -euo pipefail
say() { printf '\n▶ %s\n' "$1"; }
[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] || { echo "M1 이상(Apple Silicon) 맥에서만 설치할 수 있어요."; exit 1; }

SITE=https://jhlee-class.github.io/prompter/tools
FF=https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1
FF_SHA=1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1
FP_SHA=6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd
UV=https://github.com/astral-sh/uv/releases/download/0.14.0/uv-aarch64-apple-darwin.tar.gz
UV_SHA=9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1
BIN="$HOME/.local/bin"; E="$HOME/.local/share/shortform-edit"
LABEL=io.github.jhlee-class.shortform-edit
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"; LOG="$HOME/Library/Logs/shortform-edit.log"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$BIN" "$E" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"

get() { curl -fSL --progress-bar -o "$T/$2" "$1"; echo "$3  $T/$2" | shasum -a 256 -c - >/dev/null || { echo "체크섬이 맞지 않아요: $2"; exit 1; }; }

say "1/5 ffmpeg 내려받는 중 (약 60MB)"
get "$FF/ffmpeg.zip" ffmpeg.zip "$FF_SHA"; get "$FF/ffprobe.zip" ffprobe.zip "$FP_SHA"
unzip -oq "$T/ffmpeg.zip" -d "$T"; unzip -oq "$T/ffprobe.zip" -d "$T"
install -m 755 "$T/ffmpeg" "$T/ffprobe" "$BIN/"

say "2/5 uv(파이썬 설치 도구) 내려받는 중"
get "$UV" uv.tar.gz "$UV_SHA"; tar -xzf "$T/uv.tar.gz" -C "$T"
install -m 755 "$T/uv-aarch64-apple-darwin/uv" "$T/uv-aarch64-apple-darwin/uvx" "$BIN/"
xattr -d com.apple.quarantine "$BIN"/{ffmpeg,ffprobe,uv,uvx} 2>/dev/null || true

say "3/5 파이썬과 음성 인식 패키지 설치 중 (약 1GB)"
[ -x "$E/venv/bin/python" ] || "$BIN/uv" venv -q --python 3.12 "$E/venv"
"$BIN/uv" pip install -q --python "$E/venv/bin/python" "mlx-whisper==0.4.3"
curl -fsSL -o "$E/shortform_edit.py" "$SITE/shortform_edit.py"
cat > "$BIN/shortform-edit" <<W
#!/bin/sh
exec "$E/venv/bin/python" "$E/shortform_edit.py" "\$@"
W
chmod 755 "$BIN/shortform-edit"

say "4/5 음성 인식 모델 내려받는 중 (1.6GB, 몇 분 걸려요)"
"$E/venv/bin/python" -c "from huggingface_hub import snapshot_download as s; s('mlx-community/whisper-large-v3-turbo')" >/dev/null

say "5/5 자동 편집 켜는 중"
ROOT="$HOME/Library/Mobile Documents/com~apple~CloudDocs"
[ -d "$ROOT" ] || ROOT="$HOME/Movies"
mkdir -p "$ROOT/숏폼 편집/넣기" "$ROOT/숏폼 편집/완성"
cat > "$PLIST" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$BIN/shortform-edit</string><string>--watch</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$BIN:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StartInterval</key><integer>60</integer>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict></plist>
P
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
sleep 8
PY=$(cd "$E/venv/bin" && realpath python)
if grep -q "Operation not permitted" "$LOG" 2>/dev/null; then
  printf '\n⚠️  macOS가 자동 편집기의 iCloud 폴더 접근을 막았어요. 한 번만 허용해 주세요:\n'
  printf '   시스템 설정 › 개인정보 보호 및 보안 › 전체 디스크 접근 권한 › + 버튼 › Cmd+Shift+G 를 누르고 아래 경로 붙여 넣기\n   %s\n' "$PY"
fi

cat <<DONE

✅ 설치 완료
• 자동 편집: 아이폰 '파일' 앱 › iCloud Drive › 숏폼 편집 › 넣기 에 영상을 저장하면
  이 맥이 1분 안에 편집해서 › 완성 에 '이름_편집.mp4' 를 만들어요.
  같은 이름의 .txt 대본을 같이 넣으면 자막이 대본 문장으로 들어가요.
• 직접 편집: shortform-edit 영상.mp4 --script 대본.txt
• 기록 보기: $LOG
• 맥이 잠들면 편집도 멈춰요: 시스템 설정 › 에너지 › '디스플레이가 꺼져 있을 때 자동으로 잠자기 방지' 켜기
• 자동 편집 끄기: launchctl bootout gui/\$(id -u)/$LABEL
DONE
