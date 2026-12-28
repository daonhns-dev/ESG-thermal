"""PoC 실험 C0-b: 반복 통과 프레임 정합 (docs/POC_EXPERIMENT_C_DESIGN_20261224.md §2 C0).

입력: poc_c_extract.py가 만든 data/poc_c_20261224/<pair>/<B>_<t0>.npz
세션마다 카메라 숙임(수평선 행 40~140)과 초점이 달라 BEV(고정 수평선 가정) 대신 영상 좌표에서
노면 평면 homography로 맞춘다.
  1) ℃ → 고역(℃ − gaussian σ HP_SIGMA px) → 세션 FPN(같은 세션 저장 프레임 고역의 중앙값) 제거
     → robust ±3σ 자르기(차량 등 강한 값 영향 줄이기)
  2) 후보 선별: B 노면 ROI(행 158~287)와 A 후보를 1/2 축소해 마스크 NCC(Padfield, FFT)로 이동만 탐색
     (|dy| ≤ 60 px, |dx| ≤ 90 px, 원 해상도 기준) → 상위 TOP_K 후보
  3) 정밀: ECC homography(cv2.findTransformECC, 이동 초기값) → 최종 마스크 NCC가 최고인 후보 채택
  4) 품질: NCC, 봉우리 비(선별 단계, 0.5 m≈10 px 밖 두 번째 최대 / 최고), 왕복 일관성
     (B t0−2·t0+2를 같은 A에 따로 맞춘 homography와, B t0+2→t0−2 자체 homography의 합성 차이,
      노면 ROI 격자점 평균 px 오차)
출력: <out>/registration.csv, 육안 검수 시트(qa_sheet_*.png), register_config.json

실행 (heat-pipe/ 에서):
  ../heat/Scripts/python.exe scripts/experiments/poc_temperature/poc_c_register.py \
      --data data/poc_c_20261224 --out results/poc_C_repeat_20261224/register_v1 [--split dev] [--limit N]
"""
import argparse
import json
import math
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))
from scripts.experiments.poc_temperature.poc_a_synthetic import H, TOP_FRAC, W  # noqa: E402
from scripts.experiments.poc_temperature.poc_c_extract import to_celsius  # noqa: E402

SEED = 20261224
HP_SIGMA = 10.0
ROI_Y0 = int(H * TOP_FRAC)  # 158, 실험 A 노면 ROI
MAX_DY, MAX_DX = 80, 120  # 선별 단계 이동 범위(px, 원 해상도)
TOP_K = 5
SCREEN_SCALE = 0.25
BP_SIGMA = (2.0, 25.0)  # 1단계(전체 화면) 대역통과
FINE_SIGMA = (1.0, 10.0)  # 2단계(노면 ROI) 대역통과
ECC_LEVELS = (0.25, 0.5, 1.0)
FINE_LEVELS = (0.5, 1.0)
PEAK_EXCL = 10
MIN_OVERLAP = 0.5
ECC_CRIT = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-5)


# ---------------------------------------------------------------- preprocessing
def highpass(raw: np.ndarray) -> np.ndarray:
    c = to_celsius(raw)
    return c - cv2.GaussianBlur(c, (0, 0), HP_SIGMA)


def clip_robust(x: np.ndarray) -> np.ndarray:
    v = x[ROI_Y0:]
    med = np.median(v)
    s = 1.4826 * np.median(np.abs(v - med)) + 1e-6
    return np.clip(x - med, -3 * s, 3 * s).astype(np.float32)


def bandpass(raw: np.ndarray, sig=BP_SIGMA) -> np.ndarray:
    c = to_celsius(raw)
    return cv2.GaussianBlur(c, (0, 0), sig[0]) - cv2.GaussianBlur(c, (0, 0), sig[1])


def clip_all(x: np.ndarray) -> np.ndarray:
    med = np.median(x)
    sd = 1.4826 * np.median(np.abs(x - med)) + 1e-6
    return np.clip(x - med, -3 * sd, 3 * sd).astype(np.float32)


def roi_mask() -> np.ndarray:
    m = np.zeros((H, W), np.uint8)
    m[ROI_Y0:] = 1
    return m


# ---------------------------------------------------------------- masked NCC (Padfield 2010)
def masked_ncc(f, mf, g, mg):
    """f(고정)·g(이동). 반환 ncc, overlap. 인덱스 (i, j) ↔ g를 (i−(Hg−1), j−(Wg−1))만큼 민 위치:
    g[r, c]가 f[r+s, c+t]에 겹친다."""
    mf = mf.astype(np.float32)
    mg = mg.astype(np.float32)
    f = f * mf
    g = g * mg
    sh = (f.shape[0] + g.shape[0] - 1, f.shape[1] + g.shape[1] - 1)
    fs = [int(2 ** math.ceil(math.log2(s))) for s in sh]

    def F(a):
        return np.fft.rfft2(a, fs)

    def corr(A, B):
        return np.fft.irfft2(A * B, fs)[: sh[0], : sh[1]]

    gr, mgr = g[::-1, ::-1], mg[::-1, ::-1]
    Ff, Fmf, Ff2 = F(f), F(mf), F(f * f)
    Fg, Fmg, Fg2 = F(gr), F(mgr), F(gr * gr)
    n = np.maximum(np.round(corr(Fmf, Fmg)), 0)
    sf, sg, sfg = corr(Ff, Fmg), corr(Fmf, Fg), corr(Ff, Fg)
    sf2, sg2 = corr(Ff2, Fmg), corr(Fmf, Fg2)
    with np.errstate(invalid="ignore", divide="ignore"):
        num = sfg - sf * sg / n
        den = np.sqrt(np.maximum(sf2 - sf * sf / n, 0) * np.maximum(sg2 - sg * sg / n, 0))
        ncc = np.where((n > 0) & (den > 1e-9), num / den, -1.0)
    return ncc, n


def screen(fb, mb, fa, scale=SCREEN_SCALE):
    """B ROI(고정)에 A 전체(이동)를 이동만으로 맞춘다. 반환: (ty, tx) 원 해상도 px(A→B), ncc, peak_ratio.
    A의 점 (r, c)가 B의 (r+ty, c+tx)."""
    sb = cv2.resize(fb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    smb = cv2.resize(mb, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
    sa = cv2.resize(fa, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    sma = np.ones_like(sa, np.uint8)
    ncc, n = masked_ncc(sb, smb, sa, sma)
    hg, wg = sa.shape
    ii, jj = np.indices(ncc.shape)
    s, t = ii - (hg - 1), jj - (wg - 1)
    ok = (n >= MIN_OVERLAP * smb.sum()) & (np.abs(s) <= MAX_DY * scale) & (np.abs(t) <= MAX_DX * scale)
    v = np.where(ok, ncc, -1.0)
    i, j = np.unravel_index(int(np.argmax(v)), v.shape)
    best = float(v[i, j])
    e = int(PEAK_EXCL * scale)
    v2 = v.copy()
    v2[max(0, i - e): i + e + 1, max(0, j - e): j + e + 1] = -1.0
    return (s[i, j] / scale, t[i, j] / scale), best, (float(v2.max()) / best if best > 0 else 1.0)


def ecc_homography(fb, mb, fa, init_ty=0.0, init_tx=0.0, init_H=None, levels=ECC_LEVELS):
    """template = B, input = A. 반환 3×3 Hm: B 좌표 x → A 좌표 Hm·x (cv2 ECC 규약), cc. 실패 시 None."""
    Hm = (np.array([[1, 0, -init_tx], [0, 1, -init_ty], [0, 0, 1]], np.float64) if init_H is None
          else init_H.astype(np.float64))
    cc = -1.0
    for sc in levels:
        S = np.diag([sc, sc, 1.0])
        Hs = (S @ Hm @ np.linalg.inv(S)).astype(np.float32)
        if sc < 1:
            b = cv2.resize(fb, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
            a = cv2.resize(fa, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
            m = cv2.resize(mb, None, fx=sc, fy=sc, interpolation=cv2.INTER_NEAREST)
        else:
            b, a, m = fb, fa, mb
        try:
            cc, Hs = cv2.findTransformECC(b, a, Hs, cv2.MOTION_HOMOGRAPHY, ECC_CRIT, m, 3)
        except cv2.error:
            return None, -1.0
        Hm = np.linalg.inv(S) @ Hs.astype(np.float64) @ S
    return Hm.astype(np.float32), float(cc)


def warp_a(fa, Hm):
    """A를 B 좌표로 옮긴다. 반환 영상, 유효 마스크."""
    flags = cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP
    aw = cv2.warpPerspective(fa, Hm, (W, H), flags=flags)
    mw = cv2.warpPerspective(np.ones((H, W), np.uint8), Hm, (W, H), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP)
    return aw, mw


def ncc_on(fb, mb, aw, mw):
    m = (mb > 0) & (mw > 0)
    if m.sum() < 1000:
        return -1.0, float(m.sum()) / max(mb.sum(), 1)
    x, y = fb[m] - fb[m].mean(), aw[m] - aw[m].mean()
    return float((x * y).sum() / (np.sqrt((x * x).sum() * (y * y).sum()) + 1e-9)), float(m.sum()) / mb.sum()


def grid_err(H1, H2):
    """노면 ROI 격자점에서 두 homography(B→A)가 보내는 위치 차 평균(px)."""
    ys, xs = np.mgrid[ROI_Y0:H:16, 0:W:16]
    p = np.stack([xs.ravel(), ys.ravel(), np.ones(xs.size)]).astype(np.float64)

    def ap(Hm):
        q = Hm.astype(np.float64) @ p
        return q[:2] / q[2:]
    return float(np.mean(np.linalg.norm(ap(H1) - ap(H2), axis=0)))


# ---------------------------------------------------------------- per-target
_G: dict = {}


def _init(fpn):
    _G["fpn"] = fpn
    _G["mask"] = roi_mask()
    _G["full"] = np.ones((H, W), np.uint8)


def prep_coarse(raw, session):
    return clip_all(bandpass(raw, BP_SIGMA) - _G["fpn"][session][0])


def prep(raw, session):  # 노면 ROI 세밀 대역
    return clip_robust(bandpass(raw, FINE_SIGMA) - _G["fpn"][session][1])


def two_stage(cb, fb, ca, fa, scr=None):
    """1단계: 전체 화면 저주파(cb·ca) 이동 선별 + ECC. 2단계: 노면 ROI 세밀(fb·fa) ECC.
    2단계가 노면 NCC를 낮추면 1단계 결과 유지. 반환 Hm, ncc, overlap, cc, screen_ncc, peak_ratio, stage."""
    mb, full = _G["mask"], _G["full"]
    (ty, tx), sn, pr = scr if scr is not None else screen(cb, full, ca)
    H1, cc1 = ecc_homography(cb, full, ca, ty, tx)
    if H1 is None:
        return None, -1.0, 0.0, -1.0, sn, pr, 0
    aw, mw = warp_a(fa, H1)
    n1, o1 = ncc_on(fb, mb, aw, mw)
    H2, cc2 = ecc_homography(fb, mb, fa, init_H=H1, levels=FINE_LEVELS)
    if H2 is not None:
        aw, mw = warp_a(fa, H2)
        n2, o2 = ncc_on(fb, mb, aw, mw)
        if n2 > n1 and grid_err(H1, H2) < 30:
            return H2, n2, o2, cc2, sn, pr, 2
    return H1, n1, o1, cc1, sn, pr, 1


def _register(path: str) -> dict:
    p = Path(path)
    d = np.load(p)
    pair = p.parent.name
    A, B = pair.split("__")
    k0 = len(d["B_idx"]) // 2
    cb = {k: prep_coarse(d["B_clip"][k], B) for k in (k0 - 2, k0, k0 + 2)}
    fb = {k: prep(d["B_clip"][k], B) for k in (k0 - 2, k0, k0 + 2)}
    ca = [prep_coarse(raw, A) for raw in d["A_frames"]]
    fa = [prep(raw, A) for raw in d["A_frames"]]
    scr = [screen(cb[k0], _G["full"], c) for c in ca]
    order = np.argsort([-x[1] for x in scr])[:TOP_K]
    row = dict(pair_id=pair, A=A, B=B, b_t0=int(d["B_idx"][k0]), n_cand=len(ca),
               screen_ncc_median=round(float(np.median([x[1] for x in scr])), 4), npz=str(p))
    best = None
    for ai in order:
        Hm, ncc, ov, cc, sn, pr, stg = two_stage(cb[k0], fb[k0], ca[ai], fa[ai], scr[ai])
        if Hm is not None and (best is None or ncc > best[1]):
            best = (int(ai), ncc, ov, cc, sn, pr, stg, Hm)
    if best is None:
        return row | dict(ok=False)
    ai, ncc, ov, cc, sn, pr, stg, Hm = best
    Hm_m = two_stage(cb[k0 - 2], fb[k0 - 2], ca[ai], fa[ai])[0]
    Hm_p = two_stage(cb[k0 + 2], fb[k0 + 2], ca[ai], fa[ai])[0]
    Hs = two_stage(cb[k0 + 2], fb[k0 + 2], cb[k0 - 2], fb[k0 - 2])[0]
    cons = grid_err(Hm_m @ Hs, Hm_p) if (Hm_m is not None and Hm_p is not None and Hs is not None) else np.nan
    top_screen = sorted([x[1] for x in scr], reverse=True)
    return row | dict(ok=True, a_best=int(d["A_idx"][ai]), a_dist_gps=float(d["A_dist_m"][ai]),
                      ncc=round(ncc, 4), overlap=round(ov, 3), ecc_cc=round(cc, 4), stage=stg,
                      screen_ncc=round(sn, 4), peak_ratio=round(pr, 4),
                      screen_contrast=round(top_screen[0] - float(np.median(top_screen)), 4),
                      H=json.dumps(np.round(Hm.astype(float), 6).tolist()), cons_err_px=round(float(cons), 2))


def session_fpn(data: Path, sessions: set) -> dict:
    """세션별 (저주파 대역, 세밀 대역) FPN = 저장 프레임 대역통과 영상의 중앙값."""
    acc = {s: [] for s in sessions}
    for f in sorted(data.glob("*/*.npz")):
        A, B = f.parent.name.split("__")
        d = np.load(f)
        if B in acc:
            acc[B].append(d["B_clip"][len(d["B_idx"]) // 2])
        if A in acc:
            acc[A].extend(d["A_frames"][::8])
    out = {}
    for s_, v in acc.items():
        if v:
            out[s_] = (np.median(np.stack([bandpass(x, BP_SIGMA) for x in v]), 0).astype(np.float32),
                       np.median(np.stack([bandpass(x, FINE_SIGMA) for x in v]), 0).astype(np.float32))
    return out


def qa_sheet(rows: pd.DataFrame, fpn: dict, out: Path, n: int) -> None:
    _init(fpn)
    sel = rows[rows.ok].sample(n=min(n, int(rows.ok.sum())), random_state=SEED)
    tiles = []

    def u8(x, m):
        s = np.percentile(np.abs(x[m > 0]), 99) + 1e-6 if (m > 0).any() else 1
        return np.where(m > 0, np.clip(x / s * 127 + 128, 0, 255), 0).astype(np.uint8)
    for i, r in sel.iterrows():
        d = np.load(r.npz)
        k0 = len(d["B_idx"]) // 2
        fb = prep(d["B_clip"][k0], r.B)
        ai = int(np.where(d["A_idx"] == r.a_best)[0][0])
        aw, mw = warp_a(prep(d["A_frames"][ai], r.A), np.array(json.loads(r.H), np.float32))
        mb = _G["mask"]
        gb, ga = u8(fb, mb)[ROI_Y0:], u8(aw, mw * mb)[ROI_Y0:]
        rgb = np.dstack([ga, gb, ga])  # 초록 = B만, 자홍 = A만, 회색 = 일치
        tile = np.hstack([cv2.cvtColor(gb, cv2.COLOR_GRAY2BGR), cv2.cvtColor(ga, cv2.COLOR_GRAY2BGR), rgb])
        tile = cv2.copyMakeBorder(tile, 16, 2, 2, 2, cv2.BORDER_CONSTANT, value=(40, 40, 40))
        cv2.putText(tile, f"#{i} {r.B}_{r.b_t0}  ncc {r.ncc:.2f} pr {r.peak_ratio:.2f} cons {r.cons_err_px:.1f}px  "
                    f"B | A(warped) | overlay", (4, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1)
        tiles.append(tile)
    for s in range(0, len(tiles), 8):
        cv2.imwrite(str(out / f"qa_sheet_{s // 8:02d}.png"), np.vstack(tiles[s:s + 8]))
    sel[["pair_id", "tod", "split", "B", "b_t0", "a_best", "ncc", "peak_ratio", "cons_err_px"]].to_csv(out / "qa_sample.csv")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--split", default=None, choices=[None, "dev", "eval"])
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--qa", type=int, default=32)
    args = ap.parse_args()
    t0 = time.time()
    data, out = Path(args.data), Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    tg = pd.read_csv(data / "targets.csv")
    tg = tg[tg.b_valid & (tg.a_valid_frac >= 0.99)]
    if args.split:
        tg = tg[tg.split == args.split]
    files = [str(data / r.pair_id / f"{r.B}_{int(r.b_t0):06d}.npz") for r in tg.itertuples()]
    if args.limit:
        files = files[: args.limit]
    fpn = session_fpn(data, set(tg.A) | set(tg.B))
    print(f"targets {len(files)}, FPN {len(fpn)} sessions ({time.time() - t0:.0f}s)", flush=True)
    with Pool(args.workers, initializer=_init, initargs=(fpn,)) as pool:
        rows = pool.map(_register, files, chunksize=2)
    df = pd.DataFrame(rows).merge(tg[["pair_id", "b_t0", "tod", "split"]], on=["pair_id", "b_t0"])
    df.to_csv(out / "registration.csv", index=False)
    if args.qa:
        qa_sheet(df, fpn, out, args.qa)
    cfg = dict(created="2026-12-24", seed=SEED, data=args.data, split=args.split, hp_sigma=HP_SIGMA, roi_y0=ROI_Y0,
               max_dy=MAX_DY, max_dx=MAX_DX, top_k=TOP_K, screen_scale=SCREEN_SCALE, bp_sigma=BP_SIGMA, ecc_levels=ECC_LEVELS, min_overlap=MIN_OVERLAP, fine_sigma=FINE_SIGMA, fine_levels=FINE_LEVELS, n=len(df),
               runtime_s=round(time.time() - t0))
    (out / "register_config.json").write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    cols = ["ncc", "peak_ratio", "screen_contrast", "cons_err_px", "overlap", "stage"]
    with pd.option_context("display.width", 220):
        print(f"ECC ok {df.ok.mean():.2f}")
        print(df[df.ok].groupby(["tod", "split"])[cols].quantile([0.25, 0.5, 0.75]).round(3).to_string())
    print(f"done {len(df)} ({time.time() - t0:.0f}s) -> {out}")


if __name__ == "__main__":
    main()
