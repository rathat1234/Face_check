# TOPST · 얼굴 도식 판정 모델

> **전체 학습 과정과 최신 결과:** [학습 설정·에포크 기록·양자화·가지치기 실험](results/README.md) · [통합 CSV](results/all_metrics.csv)

**이번 보강 실험의 선택 모델은 [04_balanced](results/04_balanced/04_balanced_results.png)** 입니다. YOLOv8s가 색상 얼굴 도식에서 두 클래스(0 = no_stroke, 1 = stroke)를 구분합니다. 얼굴 사진에서 위치를 찾는 face 탐지기는 별도 단계입니다.

## Folder layout

- [01 Baseline](results/01_baseline/): baseline training results.
- [02 Reviewed](results/02_reviewed/): 12 reviewed diagrams added.
- [03 ROI](results/03_roi/): normalized diagram input.
- [04 Balanced](results/04_balanced/): class balancing, locked threshold and test results.
- [Scripts](scripts/): training, preprocessing and ONNX inference. Run the examples below from this Ubuntu directory.


## 테스트 결과

세 목표 모두 미달했습니다. 04의 mAP50은 검증 72.6%에서 테스트 57.1%로 낮아졌습니다. 02의 동일 테스트 mAP50은 62.3%였습니다. 아래 지표는 현재 실험의 결과이며 보드 배포와 임상 성능 검증은 남아 있습니다.

| 지표 | 고정 테스트 340장 | 목표 |
|---|---:|---:|
| mAP50 | 57.1% | ≥80% |
| mAP50–95 | 56.8% | 참고 |
| 전체 이미지 정확도 | 46.2% | 참고 |
| stroke 재현율 | 42/65 (64.6%) | 참고 |
| 미검출률 | 23/65 (35.4%) | ≤20% |
| 오경보율 | 160/275 (58.2%) | ≤15% |

![고정 임계값으로 계산한 이미지 단위 알림 혼동행렬](results/04_balanced/alarm_confusion_test.png)

## 실험 순서와 검증 결과

단계 이름을 클릭하면 에포크별 학습 그래프가 열립니다. 아래 줄 네 번째 칸이 mAP50입니다. 위·아래의 같은 열에서 학습 손실과 검증 손실을 비교할 수 있습니다. 각 단계의 CSV는 에포크별 기록이며 아래 표는 저장한 가중치를 다시 평가한 값입니다.

| 단계 | 학습 장수 | 에포크 | mAP50 | mAP50–95 | 미검출률 | 오경보율 | 곡선 |
|---|---:|---:|---:|---:|---:|---:|---|
| [01 · 기본 도식](results/01_baseline/01_baseline_results.png) | 1,503 | 10 | 68.7% | 63.8% | 27/71 (38.0%) | 62/232 (26.7%) | [PR](results/01_baseline/01_baseline_PR.png) |
| [02 · 검수 12장 추가](results/02_reviewed/02_reviewed_results.png) | 1,515 | 11 | 69.1% | 64.8% | 26/71 (36.6%) | 63/232 (27.2%) | [PR](results/02_reviewed/02_reviewed_PR.png) |
| [03 · 검수 17장 추가 · 흰 배경 정규화](results/03_roi/03_roi_results.png) | 1,532 | 17 | 67.2% | 64.6% | 26/71 (36.6%) | 66/232 (28.4%) | [PR](results/03_roi/03_roi_PR.png) |
| [04 · 양성 334장 · 음성 600장 미세조정](results/04_balanced/04_balanced_results.png) | 934 | 16 | 72.6% | 72.5% | 21/71 (29.6%) | 49/232 (21.1%) | [PR](results/04_balanced/04_balanced_PR.png) |

정해 둔 검증 303장으로 각 모델의 알림 임계값을 구했습니다. 01·02도 이번 오류율 목표로 다시 계산했습니다. 미검출과 오경보의 목표 대비 초과율 중 더 큰 값을 최소화하고, 동률이면 두 오류율의 합이 작은 값을 선택했습니다. 03과 04 중 세 목표의 최대 상대 미달 폭이 가장 작은 후보를 골라 테스트에 고정 적용했습니다.

03부터 색상 도식 영역의 긴 변을 480픽셀로 맞춰 흰색 640×640 입력 중앙에 배치합니다. 박스 위치가 일정해지는 효과가 있어 알림 오류율을 함께 확인합니다. 04에서는 03의 best.pt를 불러와 음성 27개 원본 해상도 그룹에 비례해 600장을 뽑고, 양성 334장을 모두 사용했습니다.

![선택 후보의 학습·검증 그래프](results/04_balanced/04_balanced_results.png)

## 실행

입력은 얼굴 랜드마크를 그린 기존 규격의 색상 도식입니다. 원본 카메라 영상에는 먼저 같은 도식 생성 과정이 필요합니다. 별도 전달받은 ONNX를 로컬 weights/에 배치하고 Ubuntu 디렉터리에서 실행합니다.

```bash
python -m pip install onnxruntime numpy Pillow opencv-python-headless
python scripts/infer_onnx.py weights/diagram_roi.onnx results/04_balanced/locked_threshold.json face_diagram.jpg
```

전처리된 640×640 데이터에는 `--prepared`를 추가합니다. 박스 최대 클래스 점수가 0.25 이상일 때만 stroke 점수를 두 점수의 합으로 나눠 [선택 임계값](results/04_balanced/locked_threshold.json)과 비교합니다. 유효 박스가 없으면 무알림으로 집계합니다. ONNX Runtime CPU와 PyTorch의 테스트 알림 불일치는 0/340건입니다.

## 학습 조건

RTX 4060, Windows, PyTorch 2.8.0+cu126, Ultralytics 8.4.107에서 학습했습니다. Ubuntu 24.04로 옮길 때 CUDA를 지원하는 PyTorch와 Ultralytics를 준비한 후 별도 데이터 패키지의 diagram 폴더를 data/에 넣습니다. 04에는 data/diagram/에 data_balanced.yaml과 train_balanced.txt도 필요합니다.

```bash
python scripts/fit.py diagram data weights/yolov8s.pt runs --plots
python scripts/fit.py diagram data runs/diagram/weights/best.pt runs --plots --fine-tune
```

입력 640×640, 배치 8, AdamW, patience 5, seed 42. 03은 최대 30에포크와 초기 학습률 0.001, 04는 앞 10개 모듈 동결과 최대 16에포크, 초기 학습률 0.0002를 사용합니다.

## 해석 범위

제공된 이미지 라벨을 기준으로 한 실험입니다. 환자 ID가 없어 원본 해상도별로 분할했습니다. 검증 양성은 2개, 테스트 양성은 3개 해상도 그룹에 속하고 동일 인물의 증강본이 포함될 수 있습니다. 테스트셋은 이전 실험에서도 사용했습니다. 환자별 임상 판정 성능과 TOPST AI-G의 전체 처리 시간은 별도 검증이 필요합니다.
