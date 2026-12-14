# 达人筛选 · Creator shortlist

## 中文

星图、巨量算数和蒲公英后台数据不在 SocialBatchAPI 补查范围内。如有已授权导出，请按账号 ID 和日期核对，保留单独来源。公开播放量不能推算后台报价或受众画像。

> 按 [受众、主题、市场] 比较 [候选账号] 在 [日期范围] 的公开作品。按同一平台和内容形式分别比较。给每人列一条适合的理由、一个风险和一个需向本人核实的问题。

1. 先用主页核实账号，记录实际拿到的作品范围。剔除重复作品，单列置顶、合作和异常高播放的作品。标记缺失的播放量。
2. 给出每人的有效条数和播放中位数。抽一条接近中位数的作品和一条异常作品复查。可按[评论调研](tiktok-comments.md)的第一步免费试读公开讨论。单条爆款不足以证明稳定表现。
3. 输出「账号｜样本与时间｜中位数｜两条原帖｜匹配依据｜风险｜待核问题」。不推测报价、成交或人群画像，不联系达人。

## English

> Compare [creators] for [audience, topic and market] over [dates]. Keep platforms and formats separate. For each creator give one reason to consider them, one risk and one question for direct verification.

1. Confirm each profile and document coverage. Deduplicate posts. Flag pinned, sponsored and unusually popular posts. Identify missing view counts.
2. Give the measured sample size and median views. Review one typical post and one outlier. Read a free sample of public discussion as in step one of the [comment recipe](tiktok-comments.md). A single hit cannot establish consistency.
3. Return account, window, sample size, median, two source links, fit, risk and question. Avoid guesses about rates, sales or audience demographics. Do not contact creators.

```sh
yichen-research --tier free profiles youtube:@3blue1brown --with-posts --limit 20
yichen-research aggregate creator.json --top-n 5
```

每份 `creator.json` 只保留一个账号、同种作品和同一时间段。每次只比较具备同种指标的作品。

Use one account, format and window per `creator.json`. Compare only items with the same measured units.
