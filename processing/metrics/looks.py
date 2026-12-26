"""Describe how a person looks, to recognize them again later: 512 numbers per picture; the more
alike two people look, the closer their numbers. Used by detect.py. Runs only on this PC.
"""

import os
import sys

import cv2
import numpy as np
import torch

from device import best

HERE = os.path.dirname(os.path.abspath(__file__))


class Looks:
    def __init__(self):
        sys.path.append(os.path.join(HERE, "reid_model"))
        from osnet_ain import osnet_ain_x1_0

        file = os.path.join(HERE, "reid_model", "osnet_ain_x1_0_msmt17.pth")
        saved = torch.load(file, map_location="cpu", weights_only=True)
        saved = {k.removeprefix("module."): v for k, v in saved.get("state_dict", saved).items()}
        saved = {k: v for k, v in saved.items() if not k.startswith("classifier.")}
        net = osnet_ain_x1_0(num_classes=1, pretrained=False)
        fit = net.load_state_dict(saved, strict=False)
        assert not fit.unexpected_keys and all(k.startswith("classifier.") for k in fit.missing_keys)
        self.device = best()[0]
        self.net = net.eval().to(self.device)
        self.mean = torch.tensor([0.485, 0.456, 0.406], device=self.device).view(3, 1, 1)
        self.std = torch.tensor([0.229, 0.224, 0.225], device=self.device).view(3, 1, 1)
        self.out, self.crops, self.at = [], [], []

    def add(self, frame, box):
        """box None: leave this person out (their numbers become NaN)."""
        self.out.append(None)
        if box is None:
            return
        x1, y1, x2, y2 = box
        part = frame[max(0, int(y1)) : int(y2) + 1, max(0, int(x1)) : int(x2) + 1]
        self.crops.append(cv2.cvtColor(cv2.resize(part, (128, 256)), cv2.COLOR_BGR2RGB))
        self.at.append(len(self.out) - 1)
        if len(self.crops) == 64:
            self.flush()

    def flush(self):
        if not self.crops:
            return
        with torch.inference_mode():
            x = torch.from_numpy(np.stack(self.crops)).to(self.device).permute(0, 3, 1, 2).float() / 255
            v = torch.nn.functional.normalize(self.net((x - self.mean) / self.std))
        for k, row in zip(self.at, v.cpu().numpy().astype(np.float16)):
            self.out[k] = row
        self.crops, self.at = [], []

    def result(self):
        self.flush()
        nothing = np.full(512, np.nan, np.float16)
        return np.array([nothing if v is None else v for v in self.out], np.float16).reshape(-1, 512)
