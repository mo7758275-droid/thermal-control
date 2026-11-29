# Inference-only extraction of the uploaded gauge-reader-main model.
import pathlib, threading, math
import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
RN = 160
SIZE = 128
torch.set_num_threads(1)
cv2.setNumThreads(1)

def find_dial(img):
    """Dial face = bright, round hole inside the dark bezel. Tries several
    darkness levels so it works in dim and bright light."""
    h, w = img.shape[:2]
    V = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[..., 2]
    V = cv2.GaussianBlur(V, (5, 5), 0)
    best, best_score = None, 0
    for thr in (40, 55, 70, 90, 110, 130):
        dark = ((V < thr).astype(np.uint8)) * 255
        dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        cnts, hier = cv2.findContours(dark, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        if hier is None:
            continue
        for i, c in enumerate(cnts):
            if hier[0][i][3] < 0 or len(c) < 60:      # holes only
                continue
            area = cv2.contourArea(c)
            if not (0.004 * h * w < area < 0.45 * h * w):
                continue
            e = cv2.fitEllipse(cv2.convexHull(c))
            a1, a2 = e[1]
            if min(a1, a2) < 1:
                continue
            fill = area / (np.pi * a1 * a2 / 4)
            rnd = min(a1, a2) / max(a1, a2)
            if fill < 0.88 or rnd < 0.65:
                continue
            # the hole must be clearly brighter than the ring around it
            m_in = np.zeros((h, w), np.uint8)
            cv2.ellipse(m_in, e, 255, -1)
            e_out = (e[0], (a1 * 1.22, a2 * 1.22), e[2])
            m_out = np.zeros((h, w), np.uint8)
            cv2.ellipse(m_out, e_out, 255, -1)
            m_out[m_in > 0] = 0
            if m_out.sum() == 0:
                continue
            contrast = float(V[m_in > 0].mean()) - float(V[m_out > 0].mean())
            if contrast < 25:
                continue
            score = area * fill * rnd * min(contrast, 80)
            if score > best_score:
                best, best_score = e, score
    return best

def rectify(img, ellipse):
    """Warp the elliptical dial to a circle of radius RN, centred."""
    (cx, cy), (a1, a2), ang = ellipse
    t = np.deg2rad(ang)
    rot = np.array([[np.cos(t), -np.sin(t)], [np.sin(t), np.cos(t)]])
    A = rot @ np.diag([RN / (a1 / 2), RN / (a2 / 2)]) @ rot.T
    size = 2 * RN + 40
    c = np.array([size / 2, size / 2])
    M = np.hstack([A, (c - A @ np.array([cx, cy]))[:, None]])
    return M

def warp(img, M):
    size = 2 * RN + 40
    return cv2.warpAffine(img, M, (size, size), flags=cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_REPLICATE)

def white_balance(rect):
    """Make the dial face neutral and equally bright in every frame, so the
    colour thresholds do not depend on the lighting."""
    size = rect.shape[0]
    yy, xx = np.mgrid[:size, :size]
    face = np.hypot(xx - size / 2, yy - size / 2) < 0.9 * RN
    med = np.median(rect[face].reshape(-1, 3), axis=0).astype(float)
    gain = 200.0 / np.maximum(med, 8)
    return np.clip(rect.astype(float) * gain, 0, 255).astype(np.uint8)

def crop_dial(frame, M, size=SIZE):
    """Video frame + crop matrix -> the image the network sees (RGB uint8)."""
    crop = white_balance(warp(frame, M))
    return cv2.cvtColor(cv2.resize(crop, (size, size), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)

class BasicBlock(nn.Module):
    def __init__(self, cin, cout, stride):
        super().__init__()
        self.conv1 = nn.Conv2d(cin, cout, 3, stride, 1, bias=False); self.bn1 = nn.BatchNorm2d(cout)
        self.conv2 = nn.Conv2d(cout, cout, 3, 1, 1, bias=False); self.bn2 = nn.BatchNorm2d(cout)
        self.downsample = None
        if stride != 1 or cin != cout:
            self.downsample = nn.Sequential(nn.Conv2d(cin, cout, 1, stride, bias=False), nn.BatchNorm2d(cout))

    def forward(self, x):
        y = self.bn2(self.conv2(F.relu(self.bn1(self.conv1(x)))))
        return F.relu(y + (x if self.downsample is None else self.downsample(x)))

class ResNet18(nn.Module):
    """Standard ResNet-18 with one output instead of 1000 classes (11.2 M
    parameters). Input: float NCHW in 0..1. Output: the reading divided by 100."""
    def __init__(self):
        super().__init__()
        self.conv1 = nn.Conv2d(3, 64, 7, 2, 3, bias=False); self.bn1 = nn.BatchNorm2d(64)
        self.maxpool = nn.MaxPool2d(3, 2, 1)
        w = [64, 64, 128, 256, 512]
        for i in range(1, 5):
            setattr(self, f"layer{i}", nn.Sequential(BasicBlock(w[i - 1], w[i], 1 if i == 1 else 2), BasicBlock(w[i], w[i], 1)))
        self.fc = nn.Linear(512, 1)
        self.register_buffer("mean", torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1))
        self.register_buffer("std", torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1))

    def forward(self, x):
        x = (x - self.mean) / self.std
        x = self.maxpool(F.relu(self.bn1(self.conv1(x))))
        x = self.layer4(self.layer3(self.layer2(self.layer1(x))))
        return self.fc(x.mean((2, 3))).squeeze(1)

_nets = None

def load_models():
    global _nets
    if _nets is None:
        models = []
        for seed in range(3):
            net = ResNet18()
            path = pathlib.Path(__file__).parent / 'weights' / f'weights_seed{seed}.pt'
            net.load_state_dict(torch.load(path, map_location='cpu', weights_only=True))
            models.append(net.eval())
        _nets = models
    return _nets

@torch.inference_mode()
def predict_jpeg(data):
    frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None or min(frame.shape[:2]) < 64 or max(frame.shape[:2]) > 1600:
        raise ValueError('Invalid frame dimensions')
    ellipse = find_dial(frame)
    if ellipse is None:
        return {'temperature': None, 'decision': 'No dial found', 'models': []}
    crop = crop_dial(frame, rectify(frame, ellipse))
    x = torch.from_numpy(crop).permute(2, 0, 1).float().div(255).unsqueeze(0)
    each = [float(net(x).item()) * 100 for net in load_models()]
    value = float(np.mean(each))
    if not all(math.isfinite(v) and 0 <= v <= 100 for v in each):
        return {'temperature': None, 'decision': 'Reading out of range', 'models': []}
    if max(each)-min(each) > 10:
        return {'temperature': None, 'decision': 'Models disagree - check dial', 'models': [round(v,2) for v in each]}
    decision = 'Heating suggested' if value < 25 else 'Cooling suggested' if value > 30 else 'Hold / idle suggested'
    return {'temperature': round(value,2), 'decision': decision, 'models': [round(v,2) for v in each]}
