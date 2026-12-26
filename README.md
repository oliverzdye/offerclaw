# MistFold · 日常工作台

MistFold 将搜索、筛选、确认和历史记录放在同一个工作台。使用固定招呼语即可运行，自动生成招呼语是可选功能。

当前仓库按“公开代码 + 本地私有配置”组织：
- 代码、前后端页面、模板配置会进入 Git
- 真实配置、简历、数据库、日志、浏览器缓存不会进入 Git

核心能力：
- 配置化候选人画像（Profile）
- 多岗位配置与工作台单岗位启动
- 待确认队列与人工筛选
- 安全门控（`dry_run` / `require_confirmation` / `min_score`）
- AI 定制沟通语生成（OpenAI 兼容接口）

## 目录结构

- `main.py`：主入口
- `src/job_applier.py`：搜索、解析、投递主流程
- `src/ai_assistant.py`：AI 消息生成器
- `src/browser_actions.py`：通用浏览器动作执行器（OpenClaw 风格）
- `config/config.example.yaml`：运行配置模板
- `config/applicant_profile.template.json`：候选人画像模板
- `skills/mistfold/SKILL.md`：技能说明（OpenClaw 风格）
- `frontend/`：前端工作台
- `backend/api.py`：后端 API

## Web 工作台

推荐 Python 3.12、Node.js 22。先在项目根目录启动后端。

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -r backend/requirements.txt
python -m uvicorn backend.api:app --host 127.0.0.1 --port 8000
```

另开终端启动前端。

```bash
cd frontend
npm ci
npm run dev
```

打开 [工作台](http://localhost:3000/)，用邮箱与 8 至 128 个字符的密码注册。注册后直接登录，不验证邮箱归属。会话有效期 7 天，退出后失效。首次使用可在工作台点击「添加方案」，填入职位和城市。新账号默认先搜索、再人工确认。

在桌面浏览器中打开 [移动端预览](http://localhost:3000/mobile.html) 可以使用同一账号体验 390 × 844 的手机布局。小窗口会按可用尺寸缩小。

### 从方案到结果

- 保存新方案后点击「返回工作台」，即可选中该方案。用 ⌘K 或 Ctrl+K 也能按名称和城市切换方案。切换只改变当前选择，不会启动任务。
- 在工作台核对处理方式和渠道，再开始任务。需要登录时在弹出的浏览器中完成登录，回到工作台继续。任务中断时可以恢复未完成的记录。
- 需要演练时，在「系统配置」的「投递配置」里打开模拟投递并保存。运行中切换到模拟模式会影响后续处理，已经开始的发送无法撤回。若想恢复真实投递，需要启动新任务并按提示确认。
- 点击工作台的数字或近七天图表可查看相应日期和状态的记录。日期按上海时间计算，成功、待核实、失败、模拟分别统计。点击最近记录可打开详情。
- 搜索方案自动保存。筛选规则和投递配置需点击「保存配置」。未保存的修改仅在当前标签页中暂存，刷新页面或退出登录会丢失。

工作台用 LP 和 BS 显示渠道。点击职位名称可查看匹配依据和待核实项。上传可提取文字的简历后，本地工作台会重新评估待确认岗位。职位描述缺失时，可在详情中补充并重算。未对照简历时初评最高 75 分，已对照简历但缺少职位描述时初评最高 85 分。

若 BS 或 LP 投递后没有明确回执，记录会显示「待核实」，不会进入重试队列。请先查看对应平台的投递记录或聊天中的简历卡片。确认已发送后，在历史记录详情中点击「标记已投递」。这只更新本地状态，不会再次发送简历。

待确认列表包含当前账号所有批次的未处理记录。每次投递请勾选同一平台的记录，核对数量和模式后再确认。已确认但未完成的记录可在历史记录中按「已确认待投递」筛选并选择。

- 每个账号从公开模板开始。账号和会话保存在 `data/accounts.sqlite3`，个人配置、投递数据库、简历与浏览器资料位于 `data/users/<随机账号ID>/`。旧版根目录配置及记录不会自动关联任何邮箱。
- Web 仅允许使用本人上传的简历。浏览器执行路径、资料目录和模型服务地址由服务端管理。命令行脚本仍使用本机独立配置。
- 分享源码时请使用经过检查的独立仓库，避免分享整个工作目录、旧提交历史、数据库、私有配置和环境文件。拿到服务器文件权限的人可以直接读取本机文件。
- 默认按个人电脑本地运行设计。请保持单进程，任务状态和实时连接驻留内存。多个账号共同使用同一主机时，桌面上的 Chrome 窗口和服务端模型额度仍由主机共享。请勿公开开发服务器。多人使用推荐各自在本机克隆运行。
- 执行 `python -m unittest discover -s tests` 验证后端。安装 Chrome 后可在前端目录运行 `npm run e2e`，使用临时测试数据库。

## ECS 子路径部署

发布至 `/mistfold/` 时，在前端目录执行 `VITE_LIEPIN_ONLY=true VITE_CLOUD_APPLY_UNAVAILABLE=true npm run build -- --base=/mistfold/`。同步更新前端产物、后端、账号服务和 Nginx 配置。部署脚本会将 `flight.jpg` 和 `favicon.svg` 安装到 `/opt/autojobfind/public/`，供登录页加载。旧入口会跳转到新首页，首次访问需要重新登录。

## 命令行配置（可选）

1. 安装依赖

```bash
pip install -r requirements.txt
```

2. 准备本地配置文件

```bash
cp config/config.example.yaml config/config.yaml
cp config/applicant_profile.template.json config/applicant_profile.json
```

然后按本地环境填写：
- `config/config.yaml`
- `config/applicant_profile.json`

3. 配置 AI（可选但推荐）

```bash
export OPENAI_API_KEY="你的key"
# 如果是兼容 OpenAI 的第三方服务
export OPENAI_BASE_URL="https://your-api-base/v1"
```

4. 首次建议先 dry-run

在 `config/config.yaml` 中设置：

```yaml
apply:
  dry_run: true
  require_confirmation: false
```

## 关键配置说明

### 低成本投递与核验

- 主投递流程使用本地 Selenium 与 DOM 状态判断，不会按每个点击调用 Computer Use 模型。审核队列先使用固定招呼语；审核后的文本会原样用于投递。
- 只有没有配置或审核招呼语、并同时启用 `apply.ai.enabled` 与 `apply.auto_greet` 时，直接投递流程才在发送前调用一次文案模型。验证码、风控与未知发送状态交给人工，不做自动绕过或盲目重试。
- BOSS 页面显示“继续沟通”会跳过；简历发送成功只接受可见聊天消息或提示中的明确凭据。若发送状态无法确认，该岗位保留已联系状态，避免重复打招呼。
- 本地运维人员可通过 `src.database.Database.get_automation_metrics()` 汇总最近 1000 次岗位处理的模型调用、输入/输出 token、每成功岗位 token、人工复核和去重次数。该指标不包含外部 Codex/Computer Use skill 的 token；目前没有价格配置，因此不估算货币成本。

`config/config.yaml` -> `apply`：
- `daily_limit`：每日最大投递数
- `dry_run`：是否仅模拟，不真实投递
- `require_confirmation`：每个职位投递前人工确认
- `min_score`：最低职位分数阈值
- `auto_greet`：是否自动发送首条消息
- `ai.enabled`：是否启用 AI 消息生成
- `ai.profile_path`：候选人画像路径
- `ai.model`：模型名
- `ai.max_message_length`：消息最大字符数

`config/config.yaml` -> `browser`：
- `user_data_dir`：浏览器持久化目录（减少重复登录）
- `profile_directory`：Chrome profile 名称

## OpenClaw 风格动作层

项目已加入通用动作执行器（`src/browser_actions.py`），支持：
- `navigate`
- `wait`（presence / clickable）
- `click`
- `type`
- `scroll`
- `snapshot`
- `extract_text`

这套动作层已经接入投递主链，后续可以复用到其他站点流程，不必再把 Selenium 操作写死在业务代码里。

## 运行模式

- 单次执行：`python main.py --mode once`
- 定时执行：`python main.py --mode scheduled`

## BS 任务中断与核实

BS 在本地运行。工作台的「检查登录」只检查当前账号的专用浏览器，不会投递或发消息。

- **安全验证**。在弹出的 BS 窗口中手动验证，在 5 分钟内回到工作台点击「已完成验证」。系统复查当前页面并结束本轮。核对历史记录后，如有剩余任务，点击「恢复中断任务」并确认。
- **限制访问或登录失效**。本轮停止。请先在 BS 确认账号状态。旧配置中的验证重试、自动切换搜索方式等选项无法关闭这一保护。
- **已联系或待核实**。开聊可能触发平台消息。看到「继续沟通」时会跳过该职位。点击后无法确认简历送达时，即使已发招呼语，也会保留「待核实」。尚未点击的已确认岗位保留供手动恢复。
- **定时任务和旧脚本**。遇到验证或限制后，定时任务暂停，需手动重启。常驻和独立招呼脚本会停止，招呼语不计入简历投递成功数。

如需在本机用 Chrome 检查发送逻辑，可在项目根目录执行以下测试。测试使用临时浏览器资料和内置页面，不访问招聘网站。

```bash
SE_OFFLINE=true PYTHONPATH=. python tests/boss_chat_smoke.py
```

## 风险与建议

- 平台页面结构与风控策略会变化，建议定期校验选择器。
- 建议优先使用 `dry_run` 验证流程，再切换到真实投递。
- 仅在平台允许的范围内使用自动化。出现验证码、滑块、二次验证时，请自行在平台处理。
- 请确保沟通内容真实，不夸大或虚构履历。

## 参考来源

- [openclaw/openclaw](https://github.com/openclaw/openclaw)
- [VoltAgent/awesome-openclaw-skills](https://github.com/VoltAgent/awesome-openclaw-skills)
- [openclaw/skills - job-auto-apply](https://github.com/openclaw/skills/tree/main/skills/veeky-kumar/job-auto-apply)
