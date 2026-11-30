# 백엔드 v0.4 — 실험 데이터 연동

기존 backend 레포에 이 ZIP의 backend 폴더 내용을 적용합니다. 프론트 변경은 없습니다. 실행 중인 서버를 종료하고 다음을 실행합니다.

```bash
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python -m uvicorn app.server:app --host 127.0.0.1 --port 8000
```

기본 DB가 `data/backend_v04.sqlite3`로 바뀌었습니다. 최초 시작 시 CSV를 다시 적재하며 기존 DB는 수정하지 않습니다. 기존 이벤트·보고를 새 DB로 이관하지 않습니다. `DB_PATH`를 이전 DB로 설정해 둔 경우 해제하거나 새 경로로 바꾸세요. 새 DB에서 sample, calibration, experiment를 사용할 수 있습니다. 기존 프론트에서 실험 CSV를 고른 뒤 새 세션을 생성하세요. 학습 결과는 서버 판별에 자동 적용되지 않습니다.

- `node + ts` 중복 키, seq=0 허용. 동일 키의 충돌은 덮어쓰지 않고 오류 처리합니다.
- v3 B 보정 적용. PM 무보정, A 습도 표시 전용, B 습도 제외. 원본 차압은 화면에 그대로, 분석에서는 부호 반전. 11/17 16:48 KST 전 모션 제외.
- `GET /api/v1/datasets/{dataset_id}/labels`: 고정본 데이터셋의 회차와 제외 플래그입니다. CANCEL 및 오염된 파일럿을 평가지표에서 제외하며 API에는 검토용으로 표시합니다.
- `python -m app.evaluate`: 오프라인 run-level leave-one-run-out 평가입니다. 각 run의 per-node eCO2·TVOC 기준값은 이벤트 시작 전 `[-40, -15)`초 버퍼에서 계산하며, 다른 라벨 이벤트와 겹치거나 기준/이벤트 데이터가 부족한 run은 제외합니다. 정규화·중심값은 매 fold의 학습 run에서만 계산하고 confusion matrix와 집계 수치만 출력합니다. 이 결과는 streaming/live 성능이 아닙니다.
- `python -m app.stability`: 2026-11-19 14:28 KST부터 2026-11-21 14:28 KST까지의 반개구간으로 실제 Engine 오프라인 replay를 수행합니다. `--drop-first-minute`은 첫 분을 제외하며 `--experiment-csv`로 해당 시간대를 담은 로컬 CSV를 지정할 수 있습니다. 요청 구간에 측정이 없으면 0건 결과를 만들지 않고 오류로 종료합니다. node+timestamp 중복을 제거하고 baseline A는 node-A minute means 기준 `CO2 > 1000 AND (PM2.5 > 35 OR PM10 > 75)`로 계산하며, 데이터가 없어 평가할 수 없는 minute 수를 별도 표시합니다. 별도 `rules.candidate.json`의 후보 설정으로만 비교하며 `rules.json`을 활성화하거나 변경하지 않습니다.
- Replay 후보에는 PM relative drop `< 0.5`와 절대 감소 `>= 5`의 동시 조건, PM missing duration, 그리고 node-A/node-B 각각 설정 가능한 TVOC delta 임계값이 포함됩니다. 임계값 민감도는 `--pm-relative-drop-less-than`, `--pm-absolute-decrease-at-least`, `--pm-missing-seconds-at-least`, `--tvoc-delta-a-greater-than`, `--tvoc-delta-b-greater-than`로 바꿀 수 있습니다. 결과는 aggregate benchmark일 뿐 검증된 production rules나 성능 보장이 아닙니다.
- 이전에 확인된 수치(offline LOO 42/70, baseline A 1,926/2,879)는 과거의 문맥 정보이며 이번 실행 결과가 아닙니다. CLI는 매 실행 시 데이터를 다시 계산하며 이 수치를 기준값이나 테스트 기대값으로 사용하지 않습니다.
- `rules.candidate.json`은 기존 `Engine.priority`의 가중 점수 후보(위험도/변화율/영향 범위/지속시간/구역 중요도 40/15/15/20/10)와 후보 범위를 기록합니다. 이 파일은 `enabled:false`, 빈 rules 상태이며 운영 `rules.json`에 적용되지 않습니다. 운영 적용에는 검토된 `priority_scoring`과 개별 검증 rule을 운영 설정에 명시적으로 복사하고 `enabled:true`로 바꾸는 별도 승인이 필요합니다. 위험도·구역 중요도 등 설정 입력, 범위, 결측 정책 및 현장 적합성을 먼저 검증해야 하며, 가중 점수는 원인 분류의 confidence가 아닙니다.
- 이벤트 데이터 필드와 기존 report API는 유지합니다. 렌더 완료 확인은 `POST /api/v1/sessions/{sid}/events/{eid}/render-ack`에 `{"event_version": 1}`을 전송합니다. 같은 event/version 재전송은 같은 응답을 반환합니다. timing은 process-monotonic clock으로 측정하며 `receipt_to_post_render_ack_upper_bound_ms`는 결정 입력 수신부터 ACK 요청이 서버에 도착할 때까지의 상한입니다(네트워크/큐 지연 포함). 이는 실제 화면 렌더링 시간을 보장하지 않습니다. 현재 값은 replay에만 해당하며 live 처리는 구현되어 있지 않습니다. ACK 및 timing 정보는 메모리 세션 범위입니다.
- SGP30 정상 회차 재정렬: 관측 시작 또는 관측된 재시작 후 12시간 지난 양쪽 값이 있는 정상 회차 10개에서 v3 대비 B 추가 오프셋 후보를 계산했습니다. 이는 챔버 내 실제 위치 차이와 센서 편차를 분리하지 못하므로 운영 화면이나 모델에 자동 적용하지 않습니다. overnight CSV는 v3 출처 확인용이며 실험 학습에 쓰지 않습니다.
- 실험 CSV·라벨·개별 회차 평가 JSON은 팀 내부 사용 자료이며 `.gitignore`에 추가했습니다. 이미 추적 중인 파일의 공개는 별도로 확인하세요. GitHub에 직접 푸시하지 않았습니다.
