# Auto Job Find (BOSS直聘 AI 自动投递)

这是一个基于 Selenium 的求职自动化投递工具，支持 BOSS 直聘与猎聘，包含前端工作台、后端 API、待确认队列和自动投递流程。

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
- `skills/boss-auto-apply/SKILL.md`：技能说明（OpenClaw 风格）
- `frontend/`：前端工作台
- `backend/api.py`：后端 API

## 快速开始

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

5. 启动后端

```bash
python3 backend/api.py
```

6. 启动前端

```bash
cd frontend
npm install
npm run dev
```

## 关键配置说明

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

项目已加入通用动作执行器（`/Users/yezhengdong/Documents/autojobfind/src/browser_actions.py`），支持：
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

## 风险与建议

- 平台页面结构与风控策略会变化，建议定期校验选择器。
- 建议优先使用 `dry_run` 验证流程，再切换到真实投递。
- 遇到验证码、滑块、二次验证时，需要人工处理后继续。
- 请确保沟通内容真实，不夸大或虚构履历。

## 参考来源

- [openclaw/openclaw](https://github.com/openclaw/openclaw)
- [VoltAgent/awesome-openclaw-skills](https://github.com/VoltAgent/awesome-openclaw-skills)
- [openclaw/skills - job-auto-apply](https://github.com/openclaw/skills/tree/main/skills/veeky-kumar/job-auto-apply)
