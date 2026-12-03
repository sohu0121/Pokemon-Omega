# Pokémon TCG Arena — 24시간 클라우드 무료 배포 가이드

내 PC가 꺼져 있어도 누구나 24시간 인터넷으로 접속해 AI 대전 · 실시간 멀티플레이(WebSocket)를 즐길 수 있습니다.
외부 패키지 설치(`pip install`)가 전혀 필요 없는 순수 Python 3 서버라 배포가 매우 간단합니다.

---

## 1단계: GitHub 저장소에 프로젝트 올리기

1. [GitHub](https://github.com/new)에서 새 저장소(예: `pokemon-tcg-arena`)를 생성합니다. (Public/Private 모두 가능)
2. 터미널에서 프로젝트 폴더로 이동해 GitHub에 푸시합니다:
   ```bash
   cd /Users/kyuhyeon/.gemini/antigravity/scratch/pokemon-tcg-online
   git init
   git add .
   git commit -m "Initial Pokémon TCG Arena"
   git branch -M main
   git remote add origin https://github.com/<본인아이디>/pokemon-tcg-arena.git
   git push -u origin main
   ```

---

## 2단계: Render에 무료 배포 (신용카드 불필요)

1. [Render](https://dashboard.render.com/)에 GitHub 계정으로 로그인합니다.
2. 우측 상단 **New +** → **Blueprint** (또는 **Web Service**)를 선택합니다.
3. 방금 올린 `pokemon-tcg-arena` 저장소를 연결합니다.
   - **Blueprint 선택 시**: 저장소에 포함된 `render.yaml`이 자동으로 읽혀 설정이 완료됩니다. **Apply** 버튼만 누르면 끝!
   - **Web Service 직접 선택 시**:
     - Runtime: `Python 3`
     - Region: `Singapore` (한국에서 가장 빠름)
     - Build Command: *(비워둠)*
     - Start Command: `python3 server.py`
     - Instance Type: `Free`
4. 약 1~2분 후 `https://pokemon-tcg-arena-xxxx.onrender.com` 주소가 생성됩니다!

---

## 3단계: 친구와 대전하기

- 생성된 `https://...onrender.com` 주소를 친구에게 공유하면 **내 컴퓨터가 꺼져 있어도** 언제든 접속할 수 있습니다.
- HTTPS 접속 시 WebSocket(`wss://`)이 자동으로 연결되어 **실시간 자동 매칭** 및 **방 코드 친선전**이 바로 작동합니다.

> **참고 (무료 플랜 절전 모드)**: Render 무료 플랜은 15분간 접속이 없으면 잠시 절전 상태가 되며, 누군가 다시 접속할 때 약 20~30초 후 자동으로 깨어납니다. 절전 없이 즉시 켜져 있게 하려면 무료 모니터링 서비스([UptimeRobot](https://uptimerobot.com/) 등)에서 `https://내주소.onrender.com/healthz`를 10분마다 ping하도록 등록하면 됩니다.
