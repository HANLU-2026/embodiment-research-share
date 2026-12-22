#!/usr/bin/env bash
# Optional: official sources at the reviewed commits, plus the public LingBot-Touch-Tiny weights (Apache-2.0, no account).
set -euo pipefail
dest=${1:-upstream}
mkdir -p "$dest"; cd "$dest"
get() { [ -d "$2" ] || { git init -q "$2"; git -C "$2" remote add origin "https://github.com/$1/$2.git"
  GIT_LFS_SKIP_SMUDGE=1 git -C "$2" fetch -q --depth 1 origin "$3"; GIT_LFS_SKIP_SMUDGE=1 git -C "$2" checkout -q FETCH_HEAD; }; }
get unitreerobotics unitree_robotskills 13d95d396d62ca1df440970013661214411f1860
get unitreerobotics unifolm-decoupled-wbt f52d2842bf04096f1f071c135e820daf7de52c28
get robbyant lingbot-touch dec8025b212e7099b235cc2ef13a4921a7e59545
mkdir -p lingbot-touch-tiny; cd lingbot-touch-tiny
rev=f23969ccd4b6bba2163e69cc05a577455a075fe9
for f in config.json encoder.pt LICENSE; do
  [ -f "$f" ] || curl -fsSL -o "$f" "https://huggingface.co/robbyant/lingbot-touch-tiny/resolve/$rev/$f"
done
sha256sum -c <<'SUM'
233a1ed8ba7b9654d41586f5bdb34b13aa869032a921a8c8916caac217e9bc57  config.json
ddb8b435963348fff5b8a83bb48f995978dc8841d82f87be007c775bf5a88055  encoder.pt
SUM
