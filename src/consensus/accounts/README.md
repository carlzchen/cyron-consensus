# accounts：登录、用户、关注列表（US-01, US-02）

## HTTP（contracts/openapi.yaml x-module: accounts）
`POST /auth/login`、`GET /me`、`GET/POST /users`、`PATCH /users/{user_id}`、`GET /watchlists/me`、`GET /watchlists/team`、
`POST /watchlists/{id}/items`、`DELETE /watchlists/{id}/items/{stock_code}`。

## 规则
- 登录：username 转小写查 `users`。顺序：不存在 → 401 INVALID_CREDENTIALS（同样耗时：对假哈希也跑一次 verify_password）；
  `is_active = 0` → 403 ACCOUNT_DISABLED；`locked_until > now` → 423 ACCOUNT_LOCKED（details.locked_until）；密码错 → 失败计数
  原子自增（data-model.md#users 的 SQL），第 5 次起锁 15 分钟，返回 401（达到锁定的那一次也返回 401）；成功 → 清零
  failed_logins 和 locked_until，返回 `core.auth.create_token`。
- 用户管理只有 admin。创建：用户名转小写，重复 → 409 USERNAME_TAKEN；密码 `core.auth.hash_password`。PATCH `unlock: true`
  清零锁定；admin 不能把自己停用或降级（422 VALIDATION_ERROR，details.reason = "self"）。
- 关注列表：数据模型 data-model.md#watchlists。`/watchlists/me` 首次访问自动创建（name = "我的关注"）。
  - 个人列表：只有 owner 能增删，别人访问 → 404 WATCHLIST_NOT_FOUND。团队列表：所有人可读；只有 pm/admin 能改，analyst → 403。
  - 添加：股票不存在 → 404 STOCK_NOT_FOUND；`in_csi300 = 0` → 422 NOT_IN_UNIVERSE；已在列表 → 200 原样返回。
    60 只上限（`get_settings().parse_limit`）按 data-model.md 的事务方案（团队行 FOR UPDATE）；超限 409 WATCHLIST_PARSE_LIMIT。
    成功添加新股票（解析集合变大）后 `core.tasks.enqueue("consensus.pipeline.enqueue_pending")`。
  - `parse_set_size` = 所有列表中 distinct stock_code 数。
- 本模块没有 Celery 任务（tasks.py 保持空）。

## 测试要点
锁定流程（第 5 次失败后正确密码也 423；锁过期后能登录）；大小写用户名；停用用户的旧 token 401；两个请求并发加第 60/61 只（用两个线程）只能成功一个。


## 评审修订（2026-10-26，优先于本文前面的内容）
- 登录顺序：① `core.ratelimit.hit(f"login:{client_ip}", 20, 60)` 超限 → 429 RATE_LIMITED；② 用户不存在 → 401（仍对假哈希跑一次
  verify_password）；③ locked_until > now → 423；④ 密码错 → 失败计数（data-model.md#users 的 SQL，注意是 `>= 5`）→ 401；
  ⑤ 密码对但 is_active = 0 → 403 ACCOUNT_DISABLED；⑥ 成功。
- 加关注的事务：**第一条语句**锁团队列表行（data-model.md#watchlist_items），再做所有权检查和计数。
- 时间列（users.updated_at、watchlist_items.added_at）由应用写 utcnow()。
