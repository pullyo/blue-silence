# 개발 환경

런타임은 외부 Python 패키지를 요구하지 않습니다. 저장소 루트에서
Python 3.11 이상과 Git으로 표준 테스트를 실행할 수 있습니다.

```sh
python3 -B -W error::ResourceWarning -m unittest discover -s tests -v
```

## 선택 사항: 병렬 테스트와 정적 검사

아래 도구는 모두 프로젝트의 `.venv-dev`에만 설치합니다. Pyright 설치에는
Node.js와 npm이 필요합니다.

```sh
python3 -m venv .venv-dev
.venv-dev/bin/python -m pip install pytest==9.2.0 pytest-xdist==3.9.0 ruff==0.17.8
npm --prefix .venv-dev install --no-save --ignore-scripts pyright@1.1.414
```

```sh
.venv-dev/bin/python -B -W error::ResourceWarning -m pytest -q -n 2 --dist loadfile
.venv-dev/bin/python -m ruff check ownerchef tests
.venv-dev/node_modules/.bin/pyright --pythonpath .venv-dev/bin/python
```

직렬 pytest와 비교하려면 pytest 명령에서 `-n 2 --dist loadfile` 대신
`-n 0`을 사용하세요. 기존 unittest 명령은 그대로 쓸 수 있습니다.
CI는 Python 3.11과 3.14에서 unittest를 실행하며, 3.11에서는 Ruff로
기초 오류도 검사합니다. Pyright는 기본 모드로 `ownerchef/`만 검사하고,
기존 진단을 정리하기 전까지 CI 필수 검사에 넣지 않습니다.
