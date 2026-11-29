# Danbooru 이미지 수집기

Danbooru 공개 게시물을 프리셋 태그로 검색하고, 조건에 맞는 파일을 지정한 폴더에 저장하는 Windows 프로그램입니다.

## 기능

- 긍정 태그와 제외 태그를 프리셋별로 저장
- 체크한 여러 프리셋을 한 번에 수집
- 프리셋마다 별도의 저장 하위 폴더와 진행 위치 사용
- 새 게시물 주기 감시 또는 기존 게시물 가져오기
- 기존 게시물 가져오기에서 업로드 날짜 범위 지정
- 내려받을 상위 폴더 선택

## 실행

최신 EXE를 내려받아 쓰기 권한이 있는 폴더에 두고 실행하세요. Python 설치 없이 기본 브라우저에서 화면이 열립니다. 프로그램을 종료할 때는 검은 실행 창에서 `Ctrl+C`를 누릅니다. [Windows EXE 바로 다운로드](https://github.com/rla850430-del/danbooru-collector/releases/latest/download/DanbooruWatcher_Folder.exe)

## 소스에서 빌드

Python 3가 설치된 Windows에서 `build_exe.bat`를 실행합니다. PyInstaller 설치에 인터넷 연결이 필요할 수 있습니다. 빌드 결과는 `dist/DanbooruWatcher_Folder.exe`입니다.

## 데이터 위치

- 프리셋 설정: 실행 파일 옆의 `watcher_presets.json`. 같은 브라우저에서 기존 프리셋을 열면 파일로 옮깁니다.
- 진행 상태: 실행 파일 옆의 `watcher_data.json`
- 이미지: 화면에서 지정한 상위 폴더 아래 프리셋·등급별 폴더

이미지, 프리셋과 진행 상태 파일은 개인 데이터이므로 Git에서 제외됩니다.

자세한 사용법은 [사용법.txt](사용법.txt)를 참고하세요.
