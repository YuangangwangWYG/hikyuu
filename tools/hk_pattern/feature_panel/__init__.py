# -*- coding: utf-8 -*-
"""特征面板（Feature Panel）：回测与因子研究的公共底座。

<b>面板是什么</b>：一张日频宽表，每行是「一只股票在一个交易日」的快照，
列是当日收盘时点已知的一组特征 + 未来若干日的收益标签。

<b>为什么要它</b>：此前每个信号研究脚本各自从 H5 重算基准、各自实现统计，
导致口径无法横向比较、结果无法复现。面板把这些固化下来：
  - 特征只在这里算一次，之后所有回测直接读
  - 口径有唯一实现，改一次全链路生效
  - 每个样本都带 <code>_meta.json</code>（口径版本、参数、生成时间），可复现

<b>无前视约束</b>（最重要的一条）：
  特征列只能用<b>当日收盘时点已知</b>的信息；
  标签列（未来收益）可以引用未来数据，但必须以 <code>fwd_*</code> 前缀区分，
  任何特征筛选都不得使用 <code>fwd_*</code> 列。

用法：
    # 构建全市场面板（默认最近可用的交易日）
    python3 -m tools.hk_pattern.feature_panel.build --start 20261001 --end 20261216

    # 只看数据质量
    python3 -m tools.hk_pattern.feature_panel.build --check
"""
__all__ = ['schema', 'builder', 'labels']
