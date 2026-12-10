"""Infer a Two_Face alarm from one colored facial diagram using the selected ONNX export."""
import argparse
import io
import json
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image
from standardize_diagram import standardize_diagram


def image_tensor(path, prepared):
    with Image.open(path) as source:
        image = source.convert("RGB")
    if not prepared:
        image, _, _ = standardize_diagram(image)
        # Match the saved learning/evaluation input, including its JPEG encoding.
        encoded = io.BytesIO()
        image.save(encoded, format="JPEG", quality=95, subsampling=0)
        encoded.seek(0)
        with Image.open(encoded) as stored:
            image = stored.convert("RGB")
    if image.size != (640, 640):
        raise ValueError("Prepared input must be a 640 x 640 diagram")
    return np.ascontiguousarray(np.asarray(image, dtype=np.float32).transpose(2, 0, 1)[None] / 255)


def predict(session, tensor, settings):
    output = session.run(None, {session.get_inputs()[0].name: tensor})[0]
    if output.ndim != 3 or output.shape[:2] != (1, 6):
        raise ValueError(f"Expected single-image two-class YOLO detection output, got {output.shape}")
    scores = output[0, 4:]
    index = int(scores.max(axis=0).argmax())
    negative, positive = map(float, scores[:, index])
    confidence = max(negative, positive)
    found = confidence >= settings["minimum_box_score"]
    relative = positive / max(negative + positive, 1e-12)
    return dict(valid_box=found, alarm=bool(found and relative >= settings["threshold"]),
                relative_stroke_score=relative, threshold=settings["threshold"],
                box_confidence=confidence, xywh_640=output[0,:4,index].tolist() if found else None)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("onnx",type=Path)
    ap.add_argument("decision",type=Path,help="evaluation/locked_threshold.json")
    ap.add_argument("diagram",type=Path,help="A precomputed colored facial diagram")
    ap.add_argument("--prepared",action="store_true",help="Image is already standardized as in the supplied dataset")
    args = ap.parse_args()
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    session = ort.InferenceSession(str(args.onnx), sess_options=opts, providers=["CPUExecutionProvider"])
    settings = json.loads(args.decision.read_text(encoding="utf-8"))
    print(json.dumps(predict(session, image_tensor(args.diagram, args.prepared), settings), indent=2))
