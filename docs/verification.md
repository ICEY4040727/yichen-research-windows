# 按实际结果核验 16 × 9 社媒能力

`matrix --ledger` 为 16 个平台的九类能力生成独立记录。没有样本时，记录只展示当前声明的路径和限制。公开报价、可下单状态、上游试采和实际收到的数据分别核对。

## 记录一次查询

保存查询的标准 JSON 输出，保留 `items`、`count`、`input_delivery`、`product_delivery` 和错误信息。对照原始查询逐项核对，尤其是同平台多个目标分别从免费和付费渠道返回的情况。使用执行时的 Skill 版本、带时区的采集时间和原查询选用的 `--tier`。如果当时使用自动模式，填写 `auto`。以下命令中的样本时间和版本仅为示例。

```sh
yichen-research matrix --ledger > ledger-0.json
yichen-research matrix --history ledger-0.json --record result.json \
  --captured-at 2026-12-15T21:30:00+08:00 --source-version 0.10.0 \
  --route free > ledger-1.json
yichen-research matrix --history ledger-1.json --format markdown
```

每次从上一份记录生成新文件。避免将输出重定向至输入文件。需要合并多份记录时可以重复传入 `--history`。同一时间、文件摘要、平台、产品、路径、版本的相同样本只记一次。记录仅从显式指定的文件读取。保留完整 JSON 作为下一次输入。筛选平台或产品时，输出只包含所选范围。

```sh
yichen-research matrix --history ledger-1.json --product comments --fresh-days 3 --format markdown
yichen-research matrix --history ledger-1.json --platform youtube --product transcript
yichen-research matrix --history ledger-1.json --live --rates --format markdown
```

前两条命令离线运行。第三条额外读取当前公开状态和价目，不会提交样本、发起报价或下单。重新导入时始终从当前目录和命令参数产生路径、价格及有效期，旧文件中的状态和价格不会作为最新信息使用。

## 如何判断

| 记录 | 含义 |
|---|---|
| `candidate_routes` | 当前目录提供的候选层。离线时付费入口可能待核。官方和本地来源需要满足接入要求。 |
| `last`、`latest_by_route` | 本格最近一次观测及每个查询模式最近一次观测。不同目标、查询方式、关键词和数据量的单次结果不能代表整个平台。 |
| `observed`、`limited` | 取得相应数据，或仅取得部分证据。只统计具有交付证据的条目。部分输入失败、缺失或待处理时，成功部分仍可查。 |
| `pending`、`failed`、`missing`、`empty` | 等待完成、请求失败、未取得所需能力、回执明确说明结果为空。未返回不代表确认为空。 |
| `historical`、`stale` | 来源版本不同，或同版本已超过有效期。默认 7 天，可用 `--fresh-days 1` 至 `--fresh-days 365` 调整。 |
| `unverified`、`no_route`、`route_changed` | 尚未导入样本、无当前候选路径、历史采样路径当前未列出。原记录仍可查。 |
| `age_days`、`content_age_days` | 本次采集距今经过的整天数，以及样本中最新可解析发布日期与今天相差的 UTC 日数。缺少日期、时区不明或晚于采集的发布日期不参与计算。 |
| `fields`、`returned_items`、`evidence_items` | 相关条目实际出现的字段名、相关返回数和取得证据的条数。文字稿只看转写字段，评论只看逐条评论。 |
| `full_text` | `body_marked` 表示来源逐条标记正文，`partial` 表示包含标题或摘要等范围，`unknown` 表示未核全，`not_applicable` 表示该项不检查正文。仅有文字不能证明全文完整。 |
| `pagination` | 单一平台账号作品的明确后页信号或末页标记。缺少证明时保留 `unknown`。任务回读偏移量与平台内容分页分开。 |

## 证据和隐私

原始结果包含用户输入及内容，应保存在可控位置。导入接受小于 64 MiB 的普通 JSON 文件。记录仅保留时间、版本、字段名、计数、状态、采集模式和回执 SHA-256 等摘要。核对时将原始文件字节的 SHA-256 与 `receipt_sha256` 对照。每次合并会检查 `ledger.records_sha256` 和字段取值，发现记录损坏会拒绝导入。摘要不能证明来源身份，时间、版本和查询模式依赖记录者如实填写。

采购回执、供应商主备、供应商账单、成本估算及失败支出留在独立私有台账。向外展示公开售价时注明计费单位，并分别核对实际扣款和运行结果。无费用凭证时保留未知。验收记录不会改变路由、放宽授权或自动购买缺项。
