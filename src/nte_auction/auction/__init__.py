"""异环《即刻落槌》竞拍辅助核心包。

分层（设计与规范见 docs/model-design.md，工作模式见 §6）：
- schema / rules / interfaces —— 接口与规范：输入输出契约、竞拍规则、可替换件协议；
- catalog / grid / spawn / match / warehouse / observations —— 世界模型与观测类型；
- belief —— 信念层：粒子滤波后验（估值核心，结构观测走条件再生成）；
- opponents —— 读心层：对手类型空间、参数化行为族与在线类型推断；
- decision —— 博弈层：候选价、蒙特卡洛前瞻、混合策略选择；
- expression —— 表达层：尾数策略、意图、预案；
- records —— 数据层：对局记录、落盘、复盘（遗憾分析）、先验校准辅助；
- session —— 会话壳：MatchSession 编排单局生命周期（确定性可重放）。

感知（眼睛）与 UI（手）是独立程序，只经 schema 与本包交互。
"""

__version__ = "0.2.0"
