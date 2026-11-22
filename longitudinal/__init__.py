"""纵向验证 · Future Public Activity Prediction（longv0）。

边界一句话：T0 冻结预测，按日历重新观察同一批用户，用真实发生的公开事件
回填标签；只验证「公开行为活跃预测」，不声称平台真实流失。

P0 口径：30 天为主视界（与 silence_risk 验收模型对齐）；7/15/60 只观察、
不评分。真实采集需要本地重新查询映射（seeds/ 与 data/private/，不入公开仓）。
"""

LONGITUDINAL_VERSION = "longv0"
PRIMARY_HORIZON = 30
HORIZONS = (7, 15, 30, 60)
__all__ = ["LONGITUDINAL_VERSION", "PRIMARY_HORIZON", "HORIZONS"]
