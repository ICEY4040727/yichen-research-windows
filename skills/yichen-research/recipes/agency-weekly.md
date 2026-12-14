# 机构周报 · Agency weekly report

## 中文

> 整理 [客户] 在 [起止时间、时区] 的内容周报。按 [平台、账号清单] 分组。用同样的账号和取样范围对照 [上周文件]。先列缺失账号和日期。给出本周表现、值得复核的变化、两条下周要验证的问题，每条附原帖。

1. 只用已获准的导出或公开来源。核对作者和发布时间。置顶旧帖不计本周新增。跨平台转发分列。抓取时间写在报告中。
2. 同账号同平台按作品编号去重。给出合格作品数、指标有值条数和中位数。样本范围不同就标为不可比，缺值留空。评论引用用[逐条分析](tiktok-comments.md)，各平台明细都可以，标出抽样范围。
3. 交付「账号｜本周作品数｜有效播放样本｜播放中位数｜同口径上周值｜代表作｜缺口」。另附一条反例。只交周报草稿，不代发。

## English

> Prepare a weekly report for [client] over [dates and time zone] using [platforms and handles]. Compare with [previous export] for the same accounts and sample coverage. List missing accounts and dates first. Cite posts for changes worth checking and propose two questions for next week.

1. Use approved exports or public sources. Verify author and publication time. Exclude older pinned posts from new releases. Separate cross-posts by platform. State capture time.
2. Deduplicate by platform, account and post ID. Give eligible counts, measured counts and medians. Mark mismatched coverage as incomparable. Leave missing metrics blank. Cite [sampled comments](tiktok-comments.md) with scope.
3. Return a draft with account, posts, measured views count, median views, comparable prior value, example URL and gaps. Include one counterexample. Do not send it.

```sh
yichen-research --tier free profiles youtube:@3blue1brown --limit 20
yichen-research aggregate weekly.json --top-n 10
```

`weekly.json` 是按时间和账号筛过的单组结果。聚合命令不会自动筛选日期。

Use one date-filtered account group per `weekly.json`. The aggregate command cannot infer a date window.
