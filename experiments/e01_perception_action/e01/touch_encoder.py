"""Optional adapter to the official LingBot-Touch encoder. Advisory only: its output is logged, never used by the
safety kernel, because the release provides representations without a contact or force head."""
from collections import deque
import sys
import threading
import time

import numpy as np

from .events import OFFICIAL_MODEL, UNTRAINED_MODEL

FRAMES = 16


class LingBotTouch:
    def __init__(self, repo, bundle=None, untrained_config=None):
        """repo: checkout of robbyant/lingbot-touch. bundle: directory with the released config.json and encoder.pt.
        untrained_config: runs the official code with random weights instead, to test plumbing only."""
        sys.path.insert(0, str(repo))
        import torch
        from data_interfaces.xhand import XHandToMagnetic96Input
        from tactile_jepa_inference import EncoderConfig, TargetEncoder, load_encoder
        self.torch, self.adapter = torch, XHandToMagnetic96Input()
        if bundle is not None:
            self.encoder, self.evidence = load_encoder(bundle, device="cpu"), OFFICIAL_MODEL
        else:
            torch.manual_seed(0)
            self.encoder = TargetEncoder(EncoderConfig.from_dict(untrained_config))
            self.evidence = UNTRAINED_MODEL

    def encode(self, window, hand="right"):
        """window: raw XHand counts [T,5,120,3] -> latent [N,C] as numpy."""
        raw = self.torch.from_numpy(np.asarray(window, np.float32))[None]
        return self.adapter(raw, hand=hand).encode(self.encoder).latent[0].numpy()


class EncoderWorker:
    """Encodes the newest 16-frame window in its own thread so a slow model cannot delay control."""

    def __init__(self, source, encoder, log):
        self.source, self.encoder, self.log = source, encoder, log
        self.window, self.latency_ms, self.error = deque(maxlen=FRAMES), [], None
        self._reference = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        last, fresh = None, 0
        try:
            while not self._stop.wait(0.005):
                frame = self.source.frame
                if frame is not None and frame.seq != last:
                    last, fresh = frame.seq, fresh + 1
                    self.window.append(frame)
                if len(self.window) < FRAMES or fresh < FRAMES // 2:
                    continue
                fresh = 0
                t0 = time.perf_counter()
                pooled = self.encoder.encode([f.raw for f in self.window]).mean(axis=0)
                self.latency_ms.append((time.perf_counter() - t0) * 1000)
                if self._reference is None:
                    self._reference = pooled
                cosine = float(pooled @ self._reference / (np.linalg.norm(pooled) * np.linalg.norm(self._reference)))
                self.log.emit("perception", "touch_embedding", self.encoder.evidence, input_evidence=self.window[-1].evidence,
                              last_seq=last, latency_ms=self.latency_ms[-1], cosine_to_first_window=cosine, advisory=True)
        except Exception as error:
            self.error = repr(error)
            self.log.emit("perception", "encoder_failed", self.encoder.evidence, error=self.error)

    def close(self):
        self._stop.set()
        self._thread.join(timeout=5)
