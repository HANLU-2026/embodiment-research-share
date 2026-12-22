"""Real released weights. Set LINGBOT_TOUCH_DIR (checkout) and LINGBOT_TINY_BUNDLE (config.json + encoder.pt)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO, BUNDLE = os.environ.get("LINGBOT_TOUCH_DIR"), os.environ.get("LINGBOT_TINY_BUNDLE")


@unittest.skipUnless(REPO and BUNDLE, "official repository or weights not provided")
class OfficialModelTests(unittest.TestCase):
    def test_adapter_equals_official_cli(self):
        import numpy as np
        import torch
        from e01.touch_encoder import LingBotTouch
        path = Path(REPO).resolve() / "sample_data/xhand/001_left.pt"
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "official.pt"
            subprocess.run([sys.executable, "infer.py", "--input-format", "xhand", "--bundle", str(Path(BUNDLE).resolve()),
                            "--input", str(path), "--output", str(out)], cwd=REPO, check=True, capture_output=True)
            official = torch.load(out, weights_only=True)["latent"][0].numpy()
        sample = torch.load(path, weights_only=True)
        model = LingBotTouch(REPO, BUNDLE)
        ours = model.encode(sample["raw"][0].numpy(), sample["hand"])
        self.assertEqual(model.evidence, "official_model_inference")
        np.testing.assert_array_equal(ours, official)
        self.assertGreater(np.abs(model.encode(np.zeros((16, 5, 120, 3))) - ours).max(), 0.1)


if __name__ == "__main__":
    unittest.main()
