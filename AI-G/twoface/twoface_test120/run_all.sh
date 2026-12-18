#!/bin/sh
# AI-G: run tcnnapp on every in/*.png, one log per image, then collect the class lines.
#   1) put here the exact tcnnapp command that worked for the 4 PNGs, with the image path as "$IMG"
#   2) sh run_all.sh            -> board_test120.txt (copy it back to the PC, run compare_board.py)
RUN='tcnnapp ... "$IMG"'        # <-- replace (keep "$IMG" where the image path goes)
mkdir -p logs
for IMG in in/*.png; do
  N=$(basename "$IMG" .png)
  eval "$RUN" > "logs/$N.log" 2>&1
done
grep -H "class:" logs/*.log > board_test120.txt
echo "images: $(ls in/*.png | wc -l)  logs with boxes: $(cut -d: -f1 board_test120.txt | sort -u | wc -l)"
