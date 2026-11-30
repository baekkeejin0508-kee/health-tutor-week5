# HEALTH QUEST Google 로그인 앱 만들기

접속코드 앱은 기존 주소 `https://health-quest-firebase-2026.streamlit.app/`에서 운영합니다. Google 학생 앱은 같은 저장소에서 새 Streamlit 앱으로 만들어 두 주소를 구분합니다.

## Streamlit Community Cloud

1. [Streamlit 워크스페이스](https://share.streamlit.io/)에서 **Create app** → **Yup, I have an app**을 선택합니다.
2. Repository에 `baekkeejin0508-kee/health-tutor-week5`, Branch에 `deploy/health-quest-google-2026`, Main file path에 `app_firebase_google.py`를 입력합니다.
3. App URL에 사용 가능한 이름을 입력합니다. 아래 설정은 `health-quest-google-2026`을 선택한 예입니다.
4. **Advanced settings → Secrets**에 기존 앱의 Firebase 서비스 계정, 교사 허용 목록 및 RAG 설정을 복사합니다. Google 앱의 `[auth]`에서 `redirect_uri`를 `https://health-quest-google-2026.streamlit.app/oauth2callback`으로 바꾸고, `cookie_secret`은 새로 만든 임의의 값을 사용합니다. 앱 주소가 다르면 콜백 주소에도 실제 주소를 넣습니다.
5. **Google Cloud → Google Auth Platform → Clients**에서 사용 중인 OAuth 클라이언트의 **Authorized redirect URIs**에 위 콜백 주소를 추가합니다. 기존 접속코드 앱의 콜백 주소도 유지합니다.
6. **Deploy** 후 교사 계정과 학생 계정에서 각각 **Google 로그인**을 시험합니다. OAuth 앱이 Testing 상태라면 시험에 사용할 계정을 Google Auth Platform의 테스트 사용자 목록에 추가합니다.

## 학생과 교사가 보는 화면

Google 학생은 첫 로그인 때 학급·이름·학번을 등록합니다. 이후 학생 화면, 모둠 대표 선택, 학습지, 답안 및 제출물에는 자동으로 배정된 꽃별명이 표시됩니다. 교사는 교사 전용 명단에서 등록 이름과 꽃별명을 대조할 수 있습니다. Google 앱에서는 반마다 최대 20명까지 겹치지 않는 꽃별명을 배정합니다.

두 앱은 기초·중급·심화 후 모의실습 자동 이동, 모둠 자동 편성, 대표의 상황 선택, 음성 및 PDF 제출, 루브릭 평가와 대표교사 최종 확정을 같은 코드로 실행합니다. 학생 명단, 모둠, 학습·제출 기록은 앱별로 저장합니다.
