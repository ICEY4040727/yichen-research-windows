# 小红书笔记调研 · Xiaohongshu notes

## 中文

> 查 [关键词] 在 [时间范围] 的公开笔记。区分读过正文、只见摘要和无法核实的条目。按使用场景整理读者关心的问题。每条给出原笔记、支持证据和一条反例。没有评论就只分析作者表达。

1. 先核对小红书和 RedNote 的来源。相同笔记编号只计一次。检查原词和正文是否匹配。榜单和索引只作线索。
2. 如果出现 `fresh_share_required`，需要当前有效的公开分享链接。不要猜访问参数，报告链接去掉查询参数。用户允许外查后才能发送关键词。
3. 输出「笔记编号｜日期｜使用场景｜作者原话｜可核实的读者原话｜原文链接｜缺口」。没有授权就不补付费评论，不把收藏量当购买量。

## English

> Review public notes for [query] during [window]. Separate verified bodies, snippets and unverified leads. Group reader questions by use case. Cite the original note, supporting evidence and a counterexample. Without comments, discuss only the author's claims.

1. Check Xiaohongshu and RedNote coverage. Count each note ID once. Verify matches in the body. Treat charts and search snippets as leads.
2. On `fresh_share_required`, obtain a current public share link. Never guess access parameters. Strip query parameters from citations. Only send the keyword externally with permission.
3. Return note ID, date, use case, author quote, verified reader quote, source and gaps. Skip paid comments without approval. Saves cannot establish purchases.

```sh
yichen-research setup xiaohongshu --format markdown
yichen-research --tier free search --query 'xiaohongshu:旅行攻略' --limit 5 --read-limit 2
```
