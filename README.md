# 思想坐标 · 哲学问答台

黄裕生思想语料的单页问答台：前端单文件页面 + 零依赖 Python 服务 + SQLite。语料公开检索，个人记录按浏览器凭证隔离；开发者后台提供实时预览、页面编辑、公益赞助人公示、语料与答案管理、Token 用量统计。

## 快速运行

```bash
cp config.example.json config.json
# 编辑 config.json，填入读者口令、开发者口令与随机密钥
PORT=8000 python3 server.py
```

访问 `http://127.0.0.1:8000/`。

- 读者页：`/`
- 内测页：`/beta`（服务端注入自动进入脚本，免手输口令）
- 开发者后台：`/admin`

> 对外正式部署时请通过反向代理提供 HTTPS，不要直接暴露 8000 端口。

## 配置说明

仓库中**不包含**真实 `config.json` 与 `data/qa.db`。首次运行请把 `config.example.json` 复制为 `config.json` 并填写：

| 字段 | 用途 |
| --- | --- |
| `access_code` | 读者访问口令 |
| `identity_secret` | 浏览器凭证派生 uid 的 HMAC 密钥，部署后不要改动，否则既有用户会变成新身份 |
| `dev_code` | 开发者后台登录口令，与读者口令独立 |
| `dev_secret` | 开发者令牌签名密钥 |
| `notice` | 页面公告 |
| `demo_payment` | 是否开启演示支付 |
| `supporters` | 公益赞助人公示名单，每行一位；后台「页面工作台」可直接编辑 |

## 目录结构

```text
.
├── admin.html                 桌面端开发者后台
├── index.html                 读者单页应用
├── server.py                  HTTP 服务、鉴权、记账、静态路由
├── admin_api.py               后台只读/写入 API
├── scripts/
│   ├── qa_engine.py           四态回答引擎：direct / general / retrieval / empty
│   └── search.py              加权检索
├── references/
│   ├── corpus-index.json      105 项语料索引
│   ├── citations.json         引文证据数据
│   ├── corpus-main.zip        六本著作语料包
│   ├── corpus-new-four.zip    新增四篇文章语料包
│   ├── q70/                   87 题既有答案
│   └── source-universalism.txt
├── vendor/                    本地托管的 WorkBuddy Cloud SDK
├── config.example.json        脱敏配置模板
└── .gitignore                 排除本地口令、数据库与缓存
```

## 开发者后台

访问 `/admin`，用 `dev_code` 登录。后台包含：

- **总览**：使用者、提问、Token、调用趋势与模式分布
- **页面工作台**：实时预览、配色/标题/品牌名快捷调整、公益赞助人公示编辑、完整源码编辑、保存自动备份与一键回滚
- **使用者管理**：额度调整、删除使用者
- **提问记录**：全局检索、详情与删除
- **Token 用量**：按模型汇总与调用明细
- **语料与答案**：105 项语料与 87 题答案的检索和编辑，保存后自动重载检索引擎
- **调试台**：不消耗读者额度地测试回答
- **系统设置**：口令、公告、支付开关、数据导出与操作日志

后台接口要求 `X-Dev-Token`，登录令牌 12 小时有效；所有写操作记入操作日志。

## 安全边界

- 无读者口令只能拿到静态页面，`/api/*` 返回 401（`/api/health` 除外）。
- 用户 uid 由服务端从 `X-Client-Token` 用 HMAC 派生，前端传来的 uid 会被忽略。
- 积分、额度、套餐以服务端 SQLite 为准，前端传来的状态会被忽略。
- 套餐目前为模拟开通，不涉及真实支付。
- 请勿把 `config.json`、`data/`、`*.db` 提交到仓库。

## 数据

运行时数据位于 `data/qa.db`。发布沙箱重启可能重置数据，正式部署请把 `data/` 挂到持久卷，并在后台「系统设置」定期导出。
