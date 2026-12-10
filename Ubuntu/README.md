# Ubuntu · 얼굴 마비 판정 모델 (학습·최적화)

카메라 얼굴 사진을 색상 도식으로 바꾼 뒤, YOLOv8s가 도식에서 **얼굴 마비(뇌졸중 의심 징후) 있음/없음**을 판정합니다. 학습은 PC(RTX 4060)에서 하고, 가지치기·INT8 양자화를 거쳐 TOPST AI-G에 올리는 것이 목표입니다.

```
카메라 사진 → 얼굴 검출 → 68점 랜드마크 → 색상 도식(640×640) → YOLOv8s 판정 → 알림
```

## 현재 결과

| 모델 | 크기 | 시험 mAP50 | 시험 AUC | 비고 |
|---|---:|---:|---:|---|
| [04 클래스 비율 조정](results/04_balanced/) | 42.6 MiB | 57.1% | – | 기존 데이터 기준 선택 모델 |
| [06 가지치기 25% + INT8](results/06_new_training/) | 6.5 MiB | 59.3% | 0.600 | 연산량 44% 감소, 보드 탑재 후보 |
| 07 데이터 보강(팀 + MEEI) | – | – | – | 학습 예정 |

- 목표(mAP50·정확도 80% 이상)는 아직 미달입니다. 검증 점수는 높지만 시험에서 떨어지는데, 서로 다른 마비 사례가 11개 원본 그룹뿐이라 일반화가 어렵기 때문입니다. 07에서 임상 라벨이 있는 MEEI 데이터를 추가해 보강합니다.
- 모든 수치는 PC(ONNX Runtime)에서 평가한 값입니다. AI-G 실측은 아직 없습니다.
- 전체 수치: [통합 CSV](results/summary/all_metrics.csv) (비율은 0~1, 빈칸은 미기록 또는 해당 없음)

## 폴더

| 폴더 | 내용 |
|---|---|
| [results/00_face_detection](results/00_face_detection/) | 실사 사진 얼굴 위치 검출 (도식 판정과 별도) |
| [results/01_baseline](results/01_baseline/) | 기본 도식 학습 (회색 레터박스) |
| [results/02_reviewed](results/02_reviewed/) | 검수 도식 12장 추가 |
| [results/03_roi](results/03_roi/) | 검수 17장 추가 + 흰 배경 정규화(ROI) |
| [results/04_balanced](results/04_balanced/) | 03에서 이어 학습, 클래스 비율 조정 |
| [results/05_existing_model_optimization](results/05_existing_model_optimization/) | 기존 모델 사후 양자화·가지치기 비교 (재학습 없음) |
| [results/06_new_training](results/06_new_training/) | 새 학습 → 구조 가지치기 25% → 회복 학습 → 양자화 |
| [results/summary](results/summary/) | 전체 실험 통합 지표 |
| [scripts](scripts/) | 학습(`fit.py`), 도식 정규화(`standardize_diagram.py`), ONNX 추론(`infer_onnx.py`) |

## 실행

ONNX 가중치는 저장소에 없습니다. 따로 받아서 `weights/`에 넣고 이 폴더에서 실행합니다.

```bash
python -m pip install onnxruntime numpy Pillow opencv-python-headless
python scripts/infer_onnx.py weights/diagram_roi.onnx results/04_balanced/locked_threshold.json face_diagram.jpg
```

- 입력은 색상 도식 이미지입니다. 카메라 원본은 먼저 도식으로 바꿔야 합니다.
- 이미 640×640으로 정규화된 도식이면 `--prepared`를 붙입니다.
- 판정 규칙: 최고 점수 박스의 점수가 0.25 이상일 때 stroke / (stroke + no_stroke)를 [고정 임계값](results/04_balanced/locked_threshold.json)과 비교합니다.

## 학습

```bash
python scripts/fit.py diagram data weights/yolov8s.pt runs --plots
python scripts/fit.py diagram data runs/diagram/weights/best.pt runs --plots --fine-tune
```

데이터는 저장소에 없으며 `data/diagram/`에 넣어 사용합니다. 모든 실험은 YOLOv8s, AdamW, 입력 640×640, seed 42입니다. 에포크는 "완료/상한"이고, 06의 학습 목록 2,200개는 오버샘플링 후 수(고유 원본 1,532장)입니다.

| 실험 | 학습 이미지 | 에포크 | 선택 에포크 | 배치 | 초기 학습률 | 시간(초) |
|---|---:|---:|---:|---:|---:|---:|
| [00](results/00_face_detection/training_settings.json) | 70 | 11/30 | 6 | 8 | 0.001 | 37 |
| [01](results/01_baseline/training_settings.json) | 1,503 | 10/30 | 5 | 8 | 0.001 | 492 |
| [02](results/02_reviewed/training_settings.json) | 1,515 | 11/30 | 6 | 8 | 0.001 | 580 |
| [03](results/03_roi/training_settings.json) | 1,532 | 17/30 | 미기록 | 8 | 0.001 | 761 |
| [04](results/04_balanced/training_settings.json) | 934 | 16/16 | 미기록 | 8 | 0.0002 | 341 |
| [06 기본 학습](results/06_new_training/base_training/training_settings.json) | 1,532 | 46/60 | 26 | 16 | 0.0005 | 1,430 |
| [06 회복 학습](results/06_new_training/recovery_training/training_settings.json) | 1,532 | 14/30 | 4 | 16 | 0.0002 | 475 |

04는 앞 10개 모듈을 동결했습니다. 06은 weight decay 0.005, cosine 학습률, 백본 동결, 좌우 반전 증강, stroke 3배 오버샘플링을 사용했습니다.

## 실험 결과

### 01~04 검증 (303장)

미검출률은 실제 stroke 중 놓친 비율, 오경보율은 실제 no_stroke 중 알림을 낸 비율입니다.

| 실험 | mAP50 | mAP50–95 | 미검출률 | 오경보율 | 그래프 |
|---|---:|---:|---:|---:|---|
| 01 | 68.7% | 63.8% | 27/71 (38.0%) | 62/232 (26.7%) | [학습](results/01_baseline/01_baseline_results.png) · [PR](results/01_baseline/01_baseline_PR.png) |
| 02 | 69.1% | 64.8% | 26/71 (36.6%) | 63/232 (27.2%) | [학습](results/02_reviewed/02_reviewed_results.png) · [PR](results/02_reviewed/02_reviewed_PR.png) |
| 03 | 67.2% | 64.6% | 26/71 (36.6%) | 66/232 (28.4%) | [학습](results/03_roi/03_roi_results.png) · [PR](results/03_roi/03_roi_PR.png) |
| 04 | 72.6% | 72.5% | 21/71 (29.6%) | 49/232 (21.1%) | [학습](results/04_balanced/04_balanced_results.png) · [PR](results/04_balanced/04_balanced_PR.png) |

### 04 시험 (고정 시험 340장)

| 지표 | 결과 | 목표 |
|---|---:|---:|
| mAP50 | 57.1% | ≥80% |
| mAP50–95 | 56.8% | 참고 |
| 이미지 정확도 | 46.2% | 참고 |
| 미검출률 | 23/65 (35.4%) | ≤20% |
| 오경보율 | 160/275 (58.2%) | ≤15% |

![04 시험 알림 혼동행렬](results/04_balanced/alarm_confusion_test.png)

### 05·06 최적화

- **05 (기존 모델 사후 최적화):** 모의 8비트와 비구조 가지치기 20%까지는 원본과 같았습니다. 진짜 INT8은 시험 mAP50이 7.5%p 떨어지고 CPU 추론이 2.4배 빨라졌습니다. 4비트와 재학습 없는 구조 가지치기는 성능이 무너졌습니다. [상세](results/05_existing_model_optimization/)
- **06 (새 학습 + 결합 최적화):** 가지치기 25% + INT8 모델이 6.5 MiB, 시험 mAP50 59.3%, AUC 0.600입니다. 검증 AUC(0.84~0.92)와 시험 AUC(0.56~0.66)의 차이가 커서 과적합으로 판단했습니다. [상세](results/06_new_training/)
- 대표 그래프: [06 기본 학습](results/06_new_training/base_training/plots/results.png), [06 회복 학습](results/06_new_training/recovery_training/plots/results.png), [06 결합 INT8 시험 PR](results/06_new_training/plots/pruned_int8_test/BoxPR_curve.png)

## 평가 방법

- **임계값:** 시험셋은 고르는 데 쓰지 않고 검증셋에서만 정해 시험에 그대로 적용했습니다. 01~04는 미검출·오경보 목표 대비 초과율 중 큰 값을 최소화하는 값, 06은 균형 정확도(재현율과 특이도의 평균)가 최대인 값입니다. 05는 기존 모델의 임계값을 모든 버전에 공통 적용했습니다.
- **모델 선택(01~04):** 03과 04 중 세 목표의 최대 상대 미달 폭이 가장 작은 04를 골라 시험에 적용했습니다.
- **정규화(03 이후):** 도식의 실제 그림 영역을 찾아 긴 변을 480px로 맞추고 흰색 640×640 중앙에 놓습니다.
- **04 샘플링:** 03의 best.pt에서 이어 학습했습니다. 음성은 27개 원본 해상도 그룹에 비례해 600장을 뽑고, 양성 334장은 모두 사용했습니다.
- **비교 시 주의:** 02(62.3%), 04(57.1%), 05 원본(62.6%)의 시험 mAP50은 체크포인트와 전처리가 달라 하나의 향상률로 비교하지 않습니다. 박스 혼동행렬과 이미지 단위 오경보는 다른 지표입니다.
- **보드:** 보드 변환에는 FP32 ONNX를 쓰고, INT8 QDQ ONNX는 PC에서 정확도를 미리 보는 용도입니다.

## 한계

- 프로토타입 단계의 실험이며 의학적 진단 성능은 검증하지 않았습니다. 판정 점수를 뇌졸중 확률로 해석하지 마세요.
- 환자 ID가 없어 원본 해상도 그룹 단위로 분할했습니다. 같은 사람의 증강본이 섞여 있을 수 있습니다.
- 가중치, 데이터, 보정 이미지, 개별 예측 결과는 저장소에 올리지 않습니다.
