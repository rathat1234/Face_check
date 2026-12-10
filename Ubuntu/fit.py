"""Train one YOLOv8s detector on the fixed Two_Face splits and save its best checkpoint."""
import argparse
import csv
import json
import os
from pathlib import Path
import platform
import time

def main():
    p=argparse.ArgumentParser()
    p.add_argument("task",choices=["face","diagram"])
    p.add_argument("data",type=Path)
    p.add_argument("weights",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--reviewed",action="store_true",help="Train the diagram candidate with reviewed additions")
    p.add_argument("--plots",action="store_true",help="Save native Ultralytics diagnostic figures")
    p.add_argument("--fine-tune",action="store_true",help="Run the class-balanced second stage on data_balanced.yaml")
    a=p.parse_args()
    a.out=a.out.resolve()
    os.environ.setdefault("YOLO_CONFIG_DIR",str(a.out/"settings"))
    os.environ.setdefault("YOLO_OFFLINE","true")
    os.environ.setdefault("YOLO_AUTOINSTALL","False")
    import torch
    import ultralytics
    from ultralytics import YOLO
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA-enabled PyTorch required")
    name=a.task+"_reviewed" if a.reviewed else a.task
    if a.fine_tune:
        name=a.task+"_balanced"
    if (a.out/name).exists():
        raise FileExistsError(a.out/name)
    a.out.mkdir(parents=True,exist_ok=True)
    taskdir=(a.data/a.task).resolve()
    assert taskdir.joinpath("data.yaml").is_file() and a.weights.is_file()
    start=time.monotonic()
    config=taskdir/("data_reviewed.yaml" if a.reviewed else "data.yaml")
    if a.fine_tune:
        config=taskdir/"data_balanced.yaml"
    args=dict(data=str(config),imgsz=640,epochs=30,batch=8,patience=5,lr0=.001,
              optimizer="AdamW",device=0,workers=0,seed=42,project=str(a.out),name=name,
              pretrained=True,rect=False,mosaic=0.,mixup=0.,close_mosaic=0,
              degrees=3.,translate=.035,scale=.075,fliplr=.5 if a.task=="face" else 0.,
              hsv_h=0.,hsv_s=.1 if a.task=="face" else 0.,hsv_v=.12 if a.task=="face" else 0.,
              amp=False,cache=False,plots=a.plots,verbose=False)
    if a.fine_tune:
        args.update(epochs=16,lr0=.0002,freeze=10)
    model=YOLO(str(a.weights.resolve()),task="detect")
    def log_epoch(trainer):
        print("EPOCH",trainer.epoch+1,trainer.metrics,flush=True)
    model.add_callback("on_fit_epoch_end",log_epoch)
    model.train(**args)
    run=Path(model.trainer.save_dir)
    best=run/"weights"/"best.pt"
    if not best.is_file():
        raise FileNotFoundError(best)
    epochs=list(csv.DictReader((run/"results.csv").open(encoding="utf-8-sig")))
    info=dict(task=a.task,device=torch.cuda.get_device_name(0),torch=torch.__version__,
              ultralytics=ultralytics.__version__,platform=platform.platform(),epochs=len(epochs),
              peak_alloc_mib=round(torch.cuda.max_memory_allocated()/2**20,1),
              seconds=round(time.monotonic()-start,2),classes=model.names)
    (run/"training_summary.json").write_text(json.dumps(info,indent=2),encoding="utf-8")
    print("FINISHED",info,flush=True)

if __name__=="__main__":
    main()
