# JoinQuant Small-Cap Market Breadth: Local Tushare + DeepSeek

本项目把聚宽小市值市场宽度择时策略改成可在本地运行的研究原型：

- 用 Tushare Pro 拉取 A 股基础资料、交易日、日线收盘价、`daily_basic`、申万 2021 一级行业。
- 计算两个择时信号：
  - 申万一级行业宽度：行业内股票站上 MA20 的比例。
  - 市值分组宽度：全市场按总市值从大到小分 10 组，计算每组站上 MA20 的比例。
- 在择时允许时，按流通市值从小到大选出候选股。
- 可选调用 DeepSeek API，对当日信号和候选股生成中文复盘。

> 这是本地研究工具，不构成投资建议。第一版重点是跑通数据链路和研究闭环，还没有建完整交易回测、涨跌停成交约束、滑点、手续费和容量模型。

## Setup

```bash
git clone <your-repo-url>
cd joinquant-small-cap-tushare-deepseek
python3 -m pip install -r requirements.txt
cp .env.example .env
```

在 `.env` 填入：

```bash
TUSHARE_TOKEN=your_tushare_token_here
DEEPSEEK_API_KEY=your_deepseek_api_key_here
DEEPSEEK_MODEL=deepseek-chat
```

## Run

只跑 Tushare 规则信号和候选股：

```bash
python3 run_strategy.py
```

指定日期，例如：

```bash
python3 run_strategy.py --end-date 20260513
```

调用 DeepSeek 生成复盘：

```bash
python3 deepseek_review.py
```

## Outputs

- `outputs/signal.json`：机器可读的信号、宽度和候选股。
- `outputs/current_signal.md`：可读版当日信号和候选股。
- `outputs/deepseek_review.md`：DeepSeek 生成的策略复盘。
- `data/cache/`：Tushare 本地缓存，避免重复拉取。

> `.env`、缓存和运行产物默认不提交到 Git，避免泄露私密配置或误传本地结果。

## 策略口径

行业宽度择时：

- 先计算股票是否站上 MA20。
- 再按申万 2021 一级行业聚合宽度。
- 若宽度第一的行业属于银行、有色金属、煤炭、钢铁，则空仓。

市值分组宽度择时：

- 全市场按 `total_mv` 从大到小排序，平均分成 10 组。
- 若第 1 组，也就是最大市值组，宽度排名第一，则空仓。

候选股：

- 剔除 ST、退市、科创、北交、上市不满 250 天。
- 按 `circ_mv` 从小到大排序取前 N 只。
