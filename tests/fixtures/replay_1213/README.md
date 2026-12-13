# 回放夹具：ADBE-1210 / ADBE-1213 的真实误停（审核分工重整验收，spec 2026-12-13 第十一节）

全部摘自本项目自己的运行产物与 `claude -p` 会话输出，原样保存，不含密钥或个人信息。

| 文件 | 出处 | 用途 |
|---|---|---|
| `strategy_answer_{1,2,3}.txt` | `out/ADBE-1213/strategy_rounds.md` 第 1 轮「审核者原文（第 1/2/3 次作答）」 | 当时三次都被判漏答「第1条 创意业务在生成式和智能体 AI 」 |
| `strategy_expected.json` | 第 1 次作答的条目头；漏答那一条按当时清单带尾空格 | 当时的「必须逐条作答的条目」 |
| `second_review.txt` | ADBE-1210 第二审核者 `claude -p` 会话（2026-12-10） | 写短名「AI成本率变动」，当时被记「未作答」 |
| `second_items.json` | `out/ADBE-1210/assumptions_loop.json` 的 escalation 键 | 第二审核者要答的条目全名 |
| `assume_round2.txt` / `assume_round3.txt` | `out/ADBE-1210/assumptions_rounds.md` 第 2、3 轮「本轮稿（套用补丁后）」 | S6、S74（第 2 轮）与 S101（第 3 轮）当时判代码致命 |
| `s101_self_edit.txt` | escalation「[代码] S101 数字核对」的亲改补丁 | 把整行假设改成只剩理由 |
| `brief_complement.txt` | `out/ADBE-1210/brief_failed_raw.md` | 「1 减去 …」补数句，简报连挂三稿 |
