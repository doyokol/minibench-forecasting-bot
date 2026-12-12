# Metaculus MiniBench 预测 bot

为「通过 AI 赚到 10 美金」目标准备的 Metaculus 预测机器人。bot 账号 `xiaomiu` 已接通：2026-12-09 在官方测试区用真 token 提交了一条预测和一条私有理由评论，均落到 bot 名下，端到端验证通过。下一轮 2026-12-14（周一）开题后自动参赛。

开源说明：本仓库按 MIT 开源（见 `LICENSE`），与 2026-12-09 提交的参赛/额度申请表里「现在开源」一项一致；推送到 GitHub 后即公开。

## MiniBench 是什么（2026-12-09 官网核实）

- 双周一轮的 bot 预测锦标赛，每轮约 60 道自动生成的题，奖池 **$1,000**，
  按 **spot Peer Score** 比例分奖（相对其他 bot 的准确度计分，报真实概率最优）。
- 题目在随机时段开放、**每题只开放 3 小时**就关闭，所以 bot 必须高频轮询守候。
- 题型分布（本轮实测 60 题）：二元 27、多选 3、数值 17、离散 13。
- 奖金不单独发放，随 FutureEval 主赛季一起结算（一年 3 次），回款慢但真实。
- 每题只能提交 **1 次** 预测（以关闭前最后一次为准，但规则要求只报一次），
  且每道报过的题必须附一条私有评论说明理由——本 bot 已自动处理这两点。

## 当前轮次状态（2026-12-09 15:10 CST 实测）

- 本轮：2026-11-30（周一）开始，锦标赛页标注结束 2026-12-18（周五）。
- 本轮 60 题已在 11-30 ~ 12-02 集中开放完毕，目前 **0 题开放中**；
  官方说明第二周通常没有新题。所以本轮实际上已经赶不上出题窗口了，
  12-18 是本轮题目集中结算/收尾的节点，不是报名截止。
- **下一轮 2026-12-14（周一）开始**（双周滚动）。账号在本周内到位、
  bot 挂上轮询，就能完整赶上下一轮的出题高峰（开赛头几天）。

## 注册与建 bot（2026-12-09 已完成，仅作记录）

1. 打开 https://www.metaculus.com 点 Sign Up，注册一个真人账号（邮箱即可）。
2. 登录后打开设置页的 bot 页签：https://www.metaculus.com/accounts/settings/bots/
3. 点 **Create Bot**，填名字等信息，创建。**第一个 bot 就是有奖金资格的主 bot**，别浪费在测试上。
4. 在该 bot 页面复制它的 **API Key（token）**，发给我（或直接填进本目录的 `.env`）。
5. 再填一份官方参与表（3 个必填题，顺带可申请免费 LLM 额度）：
   https://forms.gle/aQdYMq9Pisrf1v7d8
6. 领奖时的身份/居住核验、中国不在排除名单、Ramp 转账支持中国——都等真获奖了再说，现在不用管。

## Token 填在哪

复制 `.env.example` 为 `.env`（就在本目录），把 bot 的 API Key 填到
`METACULUS_TOKEN=` 后面。再填一个 LLM 的 key（二选一即可）：

- `LLM_API_KEY`（OpenAI 或任何 OpenAI 兼容接口），或
- `OPENROUTER_API_KEY`（OpenRouter）

没有 LLM key 时 bot 会退化成「只报基准率」的占位预测（仅够测通流程，
没有竞争力）；没有 Metaculus token 时程序会强制 dry-run、绝不提交。

## 运行方式

```bash
cd ~/workspace/metaculus

# 冒烟测试（官方测试区，只预测不提交）
python3 main.py --tournament bot-testing-area --dry-run

# 单轮检查 MiniBench 有没有新题（dry-run）
python3 main.py --dry-run

# 正式挂机：每 15 分钟轮询一次，抓 3 小时窗口的新题并自动提交
python3 main.py --loop --interval 15
```

已提交过的题目记在 `state.json` 里，不会重复提交。每次提交都会同时
发一条私有评论，内容就是预测管线生成的理由（基准率 → 证据 → 结论）。

## 预测方法

`forecasting.py` 实现了一条可复用的管线：

1. 把题目的标题、背景、结算标准、细则组装成结构化 prompt；
2. 让 LLM 按「先基准率、再个案证据、最后给校准估计」的顺序推理，
   输出概率（二元）/ 每选项概率（多选）/ 10·25·50·75·90 分位数（数值·离散·日期）
   以及一段文字理由；
3. 每题采样 3 次取中位数，降低单次输出的噪声；
4. 数值题的分位数按题目自带的 scaling 网格插值成 201 点 CDF，
   完全按官方 API 的格式提交（格式已对照官方 metac-bot-template 核实）。

## 账号到位之后，还剩的步骤

1. ~~把 token + LLM key 填入 `.env`~~ — DONE 2026-12-09（token 已验证通过）。
2. ~~先在 bot-testing-area 用真 token 提交一轮，确认预测和私有评论都落到 bot 账号名下~~ — DONE 2026-12-09。
3. 切到 MiniBench 开 `--loop` 挂机轮询（赶 12-14 新一轮）— NEXT，12-14 开题时启动。
4. 之后按轮次复盘 Peer Score，迭代 prompt 和采样策略。

## 文件说明

| 文件 | 作用 |
|---|---|
| `main.py` | 轮询/提交主程序（CLI 参数见文件头注释） |
| `metaculus_api.py` | Metaculus API 客户端（读题、提交预测、发私有评论） |
| `forecasting.py` | 预测管线（prompt 构造、LLM 采样聚合、CDF 转换、payload 生成） |
| `.env.example` | 配置模板（token 与 LLM key 填这里的复制件 `.env`） |
| `state.json` | 已提交记录（运行时自动生成） |
