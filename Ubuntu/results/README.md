# Two_Face 학습·최적화 기록

- [실험군별 검증·시험 통합 CSV](all_metrics.csv): 비율은 0~1이며, 빈칸은 미기록 또는 해당 없음입니다.
- [00 실사 얼굴 위치 탐지](00_face_detection/)는 얼굴 박스를 찾는 별도 실험입니다. 도식 판별 점수와 비교하지 않습니다.
- [01~04 기존 도식 학습](../README.md): 기본형, 12장 검수 보강, ROI 정규화, 클래스 비율 조정.
- [05 기존 모델 사후 최적화](05_existing_model_optimization/): 재학습 없이 개별 양자화·가지치기를 비교했습니다. 이 실험에는 결합 버전이 없습니다.
- [06 새 학습 및 결합 최적화](06_new_training/): 새 기본 학습 → 구조 가지치기 25% → 회복 학습 → 양자화. 합친 INT8은 6.51 MiB, 시험 mAP@50 59.3%, AUC 0.600, 미검출 23.1%, 오경보 61.5%입니다. AI-G 실측이 아니라 PC 평가입니다.

## 학습 단계별 실제 설정과 수치

스텝마다 학습 옵션과 시간, 에포크별 로그를 기록했습니다. 제한 에포크와 실제 완료 수를 구분합니다. 에포크별 mAP 최고점과 실제 채택한 에포크는 별도입니다. 신규 학습의 2,200개는 오버샘플링 후 목록 수이며 고유 원본 수가 아닙니다.

| 설정 | 학습 방법 | 학습 이미지 | 완료/상한 에포크 | 선택 에포크 | 배치 | 초기 학습률 | 옵티마이저 | 초 |
|---|---|---:|---:|---:|---:|---:|---|---:|
| [00_face_detection](00_face_detection/training_settings.json) | 실사 얼굴의 위치 박스 탐지. 도식 분류와 별도. | 70 | 11/30 | 6 | 8 | 0.001 | AdamW | 36.97 |
| [01_baseline](01_baseline/training_settings.json) | 기존 회색 레터박스 도식으로 기본형 학습. | 1503 | 10/30 | 5 | 8 | 0.001 | AdamW | 491.53 |
| [02_reviewed](02_reviewed/training_settings.json) | 검수 도식 12장 추가. 01과 구분해 재학습. | 1515 | 11/30 | 6 | 8 | 0.001 | AdamW | 579.58 |
| [03_roi](03_roi/training_settings.json) | 17장 추가 및 도식 ROI 정규화. 흰 캔버스의 가운데에 긴 변 480px 배치. | 1532 | 17/30 | 미기록 | 8 | 0.001 | AdamW | 761.16 |
| [04_balanced](04_balanced/training_settings.json) | 03 체크포인트 이어 학습. 양성 334장, 음성 600장으로 클래스 비율 조정. | 934 | 16/16 | 미기록 | 8 | 0.0002 | AdamW | 341.08 |
| [06_new_training/base_training](06_new_training/base_training/training_settings.json) | YOLOv8s 새 기본 학습. 오버샘플링으로 학습 목록 2,200개 구성. | 1532 | 46/60 | 26 | 16 | 0.0005 | AdamW | 1429.5 |
| [06_new_training/recovery_training](06_new_training/recovery_training/training_settings.json) | 구조 가지치기 25% 이후 학습으로 성능 회복. 뒤이어 INT8·4비트 가중치 변환. | 1532 | 14/30 | 4 | 16 | 0.0002 | AdamW | 475.0 |


## 평가 해석

- 기존 도식 02의 시험 62.3%, 04의 시험 57.1%, 사후 최적화 실험의 원본 62.6%는 각각의 기록입니다. 체크포인트와 평가 조건이 일치하지 않는 한 하나의 향상률로 비교하지 않습니다.
- 05 사후 최적화는 기존 임계값을 공통 적용했고, 06은 버전별로 검증셋에서 임계값을 정한 뒤 시험에 고정했습니다.
- 대표 그래프: [신규 기본 학습](06_new_training/base_training/plots/results.png), [회복 학습](06_new_training/recovery_training/plots/results.png), [결합 INT8 시험 PR](06_new_training/plots/pruned_int8_test/BoxPR_curve.png), [결합 INT8 박스 혼동행렬](06_new_training/plots/pruned_int8_test/confusion_matrix.png). 박스 혼동행렬과 이미지당 오경보는 다른 지표입니다.
- 보드 변환용 FP32 입력과 PC 평가용 INT8 QDQ는 별개입니다. 아직 AI-G 성능을 확인한 것으로 보고하지 않습니다.
-프로토타입 단계의 도식 실험입니다. 의학적 진단 성능은 검증하지 않았습니다. 가중치, 데이터·보정 이미지 및 개별 예측은 저장소에 올리지 않았습니다.