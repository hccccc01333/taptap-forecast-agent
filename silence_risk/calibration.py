# -*- coding: utf-8 -*-
"""沉默预测 · 概率校准（路线 1）：把分类器的排序分数变成可信概率。

为什么需要：
    AUC 只评排序，不管概率是否贴近真实发生率。Brier / 分位校准表会暴露
    「树模型概率过度自信」「训练期基准率 ≠ 测试期基准率（时间漂移）」这类问题。
    校准**不改排序**（AUC 单调变换不变），但直接改善 Brier 与「分数当概率用」的可信度。

硬规则（防泄漏）：
    校准器只能用**训练侧**数据拟合，绝不能碰测试标签。
    实现用训练侧 OOF 概率（cross-fitted）作输入——比在训练数据直接拟合更稳健：
    后者会把模型自己「看过」的过自信概率喂给校准器，导致校准器也过度自信。

两种校准器：
    platt     Platt scaling：sigmoid(a·logit(p)+b)，参数少、稳，小样本首选
    isotonic  IsotonicRegression：非参数单调映射，灵活但需更多样本

用法：
    cal = fit_calibrator(y_train, p_train_oof, method="platt")
    p_cal = cal.transform(p_test)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

METHODS = ("platt", "isotonic")


def _logit(p: np.ndarray, eps: float = 1e-6) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=float), eps, 1.0 - eps)
    return np.log(p / (1.0 - p))


@dataclass
class Calibrator:
    """校准器：持有 transform 所需的参数；method + 参数进 manifest 可复现。"""

    method: str
    transform_fn: Callable[[np.ndarray], np.ndarray]
    n_train: int

    def transform(self, prob: np.ndarray) -> np.ndarray:
        p = np.asarray(prob, dtype=float)
        if not np.isfinite(p).all():
            raise ValueError("校准输入含 NaN/inf")
        out = self.transform_fn(p)
        return np.clip(np.asarray(out, dtype=float), 0.0, 1.0)


def fit_calibrator(y_train, p_train_oof, *, method: str = "platt") -> Calibrator:
    """用训练侧标签 + OOF 概率拟合校准器（单调映射，不改排序）。"""
    if method not in METHODS:
        raise ValueError(f"未知校准方法：{method!r}（支持 {METHODS}）")
    y = np.asarray(y_train, dtype=int)
    p = np.asarray(p_train_oof, dtype=float)
    if len(y) != len(p) or len(y) == 0:
        raise ValueError("y 与 p 长度需一致且非空")
    if len(np.unique(y)) < 2:
        raise ValueError("校准需要两类标签")
    if not np.isfinite(p).all() or (p < 0).any() or (p > 1).any():
        raise ValueError("OOF 概率需在 [0,1] 内且有限")

    if method == "platt":
        # 在 logit 空间做一维逻辑回归：p_cal = sigmoid(a·logit(p)+b)
        clf = LogisticRegression(C=1e6, solver="lbfgs", max_iter=1000, random_state=7)
        clf.fit(_logit(p).reshape(-1, 1), y)
        a = float(clf.coef_[0, 0])
        b = float(clf.intercept_[0])

        def transform(pi: np.ndarray) -> np.ndarray:
            return clf.predict_proba(_logit(pi).reshape(-1, 1))[:, 1]

        return Calibrator(method="platt", transform_fn=transform, n_train=len(y))

    # isotonic：单调非参数映射，预测时对超出训练域的值做夹逼
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    iso.fit(p, y)
    return Calibrator(
        method="isotonic",
        transform_fn=lambda pi: np.asarray(iso.predict(pi), dtype=float),
        n_train=len(y),
    )


def calibration_snapshot(cal: Calibrator) -> dict:
    """进 manifest：记录方法与训练样本数（参数本身由确定性拟合复现，不落原始概率）。"""
    return {"method": cal.method, "n_train": int(cal.n_train)}
