-- 系统库结构（任务队列 / 元记忆事件 / 策略 / 快照）。
-- 与主库完全分离：主库的表集合被冻结测试写死，这里是新增的独立文件。

CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    target_id   TEXT NOT NULL,
    payload     TEXT,
    priority    INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    lease_until TEXT,
    last_error  TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_pri ON tasks(status, priority DESC, created_at);

-- 幂等：同一 (kind, target_id, payload) 同时只允许一条未完成任务。
-- 注意 payload 必须参与唯一键——否则同一条经历的不同窗口会被当成重复任务。
DROP INDEX IF EXISTS idx_tasks_open;
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_open ON tasks(kind, target_id, payload)
    WHERE status IN ('queued', 'leased');

CREATE TABLE IF NOT EXISTS events (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    at             TEXT NOT NULL,
    actor          TEXT NOT NULL,
    action         TEXT NOT NULL,
    target_kind    TEXT,
    target_id      TEXT,
    policy_id      TEXT,
    model_digest   TEXT,
    prompt_version TEXT,
    outcome        TEXT,
    detail         TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_action_at ON events(action, at);

CREATE TABLE IF NOT EXISTS policies (
    id             TEXT PRIMARY KEY,
    label          TEXT NOT NULL,
    model_digest   TEXT,
    prompt_version TEXT NOT NULL,
    capacity_min   INTEGER,
    capacity_max   INTEGER,
    window_chars   INTEGER,
    overlap_chars  INTEGER,
    drop_ratio_max REAL,
    chunking       INTEGER NOT NULL DEFAULT 0,
    dedupe_policy  TEXT NOT NULL DEFAULT 'none',
    merge_capacity_max INTEGER,
    experimental   INTEGER NOT NULL DEFAULT 1,
    schedule_json  TEXT,
    notes          TEXT,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (
    id             TEXT PRIMARY KEY,
    label          TEXT,
    db_path        TEXT NOT NULL,
    event_seq      INTEGER NOT NULL,
    head_map       TEXT NOT NULL,
    model_digest   TEXT,
    prompt_version TEXT,
    policy_config  TEXT,
    created_at     TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- P4 关联记忆（2026-12-08）
--
-- 放在系统库而不是主库：主库的表集合被冻结测试写死为 4 张，关联是**派生物**
-- （可重建、可清空），不应进入"真相来源"。
--
-- 设计要点（见 docs/P4-阶段性任务清单-20261208.md §五）：
--   * 端点只允许 experience / interpretation / fact 三类；fact 用
--     (id + item_path='facts[i]') 复合定位，因为事实没有独立 ID。
--   * relation / status 用 CHECK 写成**封闭集合**，新增类型必须改这里。
--   * 双时间：valid_at/invalid_at 是"世界里何时为真"，asserted_at/retired_at
--     是"系统何时知道/不再采信"。追加式：不 UPDATE 旧区间，新证据写新行。
--   * evidence_refs 必填：没有可定位证据的关联不能只靠模型置信度存在。
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS associations (
    id                TEXT PRIMARY KEY,
    src_kind          TEXT NOT NULL CHECK (src_kind IN ('experience', 'interpretation', 'fact')),
    src_id            TEXT NOT NULL,
    src_item_path     TEXT,
    dst_kind          TEXT NOT NULL CHECK (dst_kind IN ('experience', 'interpretation', 'fact')),
    dst_id            TEXT NOT NULL,
    dst_item_path     TEXT,
    relation          TEXT NOT NULL CHECK (relation IN (
                          'temporal_before', 'temporal_after', 'temporal_overlap',
                          'same_entity_candidate', 'same_event_candidate',
                          'shared_topic', 'related_to')),
    relation_detail   TEXT,
    status            TEXT NOT NULL CHECK (status IN (
                          'candidate', 'confirmed', 'rejected', 'retired', 'superseded')),
    evidence_refs     TEXT NOT NULL,
    valid_at          TEXT,
    invalid_at        TEXT,
    asserted_at       TEXT NOT NULL,
    retired_at        TEXT,
    retired_reason    TEXT,
    supersedes        TEXT,
    generator_kind    TEXT NOT NULL CHECK (generator_kind IN ('rule', 'llm', 'manual')),
    generator_version TEXT,
    generator_params  TEXT,
    generator_meta    TEXT,
    confirmed_by      TEXT,
    derived_from      TEXT
);

-- 同一对端点 + 同一关系，只允许一条"活着"的记录。
-- 失效（retired_at 非空）后可以再写新行，历史不删。
CREATE UNIQUE INDEX IF NOT EXISTS idx_assoc_live ON associations(
    src_kind, src_id, COALESCE(src_item_path, ''),
    dst_kind, dst_id, COALESCE(dst_item_path, ''),
    relation
) WHERE retired_at IS NULL AND status IN ('candidate', 'confirmed');

CREATE INDEX IF NOT EXISTS idx_assoc_src ON associations(src_kind, src_id);
CREATE INDEX IF NOT EXISTS idx_assoc_dst ON associations(dst_kind, dst_id);
CREATE INDEX IF NOT EXISTS idx_assoc_status ON associations(status, asserted_at);

-- ---------------------------------------------------------------------------
-- 会话工作记忆（2026-12-13）
--
-- 只服务当前这次对话，不进长期记忆；有 TTL，过期即清；
-- 整表可删可重建（派生物），不做任何事实来源。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS working_context (
    session_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, turn_index)
);

CREATE INDEX IF NOT EXISTS idx_working_context_created ON working_context(created_at);

-- ---------------------------------------------------------------------------
-- 文档元数据（2026-12-13，F14）
--
-- 标题/作者/别名是**导入时的元数据**，不进 P1 的 experiences（该表已冻结）。
-- 可整表重建：删掉后用原文头部的 "# 标题:" 重新导入即可。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS document_meta (
    experience_id TEXT PRIMARY KEY,
    title         TEXT,
    author        TEXT,
    aliases       TEXT,
    source        TEXT,
    updated_at    TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- 类型/上位词（2026-12-13，F15）
--
-- 从"正文里同时出现泛称与型号"的共现学出来的映射，确定性、可重建。
-- 例：某篇写了"水月雨星野2耳机" → (星野2, 耳机)。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS entity_type (
    name                   TEXT NOT NULL,
    type                   TEXT NOT NULL,
    evidence_experience_id TEXT NOT NULL,
    source                 TEXT,
    updated_at             TEXT NOT NULL,
    PRIMARY KEY (name, type)
);

CREATE INDEX IF NOT EXISTS idx_entity_type_type ON entity_type(type);

-- ---------------------------------------------------------------------------
-- 实体与提及（2026-12-13，F18）
--
-- 只用于"是不是同一个"的判定；永不当成事实来源，可整表重建。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS entities (
    entity_id   TEXT PRIMARY KEY,
    canonical   TEXT NOT NULL,
    type        TEXT,
    status      TEXT NOT NULL DEFAULT 'candidate',
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entity_mentions (
    entity_id     TEXT NOT NULL,
    experience_id TEXT NOT NULL,
    name          TEXT NOT NULL,
    start         INTEGER NOT NULL,
    end           INTEGER NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (entity_id, experience_id, name)
);

CREATE INDEX IF NOT EXISTS idx_entity_mentions_exp ON entity_mentions(experience_id);
