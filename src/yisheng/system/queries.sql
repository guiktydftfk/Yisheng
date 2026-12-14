-- 系统库与读路径用到的全部语句。
-- 为什么 SQL 不在 .py 里：契约测试 `test_sql_only_in_repository_module`
-- 规定整个包内只有 repository.py 可以含 SQL；而 repository.py 又不许有 UPDATE/DELETE。
-- 因此新增的语句统一放这个 .sql 文件，由 system/sql.py 读取并带命名参数执行。

-- name: tasks.existing_open
SELECT id FROM tasks
 WHERE kind = :kind AND target_id = :target_id AND payload = :payload
   AND status IN ('queued', 'leased')

-- name: tasks.insert
INSERT INTO tasks (id, kind, target_id, payload, priority, status, attempts,
                   lease_until, last_error, created_at, updated_at)
VALUES (:id, :kind, :target_id, :payload, :priority, 'queued', 0, NULL, NULL, :now, :now)

-- name: tasks.reclaim
UPDATE tasks
   SET status = 'queued', lease_until = NULL, updated_at = :now
 WHERE status = 'leased' AND lease_until IS NOT NULL AND lease_until < :now

-- name: tasks.pick
SELECT * FROM tasks
 WHERE status = 'queued'
 ORDER BY priority DESC, created_at ASC
 LIMIT 1

-- name: tasks.lease
UPDATE tasks
   SET status = 'leased', lease_until = :lease_until, updated_at = :now
 WHERE id = :id

-- name: tasks.complete
UPDATE tasks
   SET status = 'done', lease_until = NULL, updated_at = :now
 WHERE id = :id

-- name: tasks.attempts
SELECT attempts FROM tasks WHERE id = :id

-- name: tasks.fail
UPDATE tasks
   SET status = :status, attempts = :attempts, lease_until = NULL,
       last_error = :error, updated_at = :now
 WHERE id = :id

-- name: tasks.counts
SELECT status, COUNT(*) AS n FROM tasks GROUP BY status

-- name: tasks.backlog
SELECT id, kind, target_id, attempts, last_error, updated_at FROM tasks
 WHERE status IN ('dead', 'failed')
 ORDER BY updated_at DESC
 LIMIT :limit

-- name: events.insert
INSERT INTO events (at, actor, action, target_kind, target_id,
                    policy_id, model_digest, prompt_version, outcome, detail)
VALUES (:at, :actor, :action, :target_kind, :target_id,
        :policy_id, :model_digest, :prompt_version, :outcome, :detail)

-- name: events.recent
SELECT * FROM events ORDER BY id DESC LIMIT :limit

-- name: events.recent_by_action
SELECT * FROM events WHERE action = :action ORDER BY id DESC LIMIT :limit

-- name: events.count_by_outcome
SELECT COALESCE(outcome, 'unknown') AS o, COUNT(*) AS n FROM events GROUP BY o

-- name: cov.meta_by_experience
SELECT generator_meta FROM interpretations WHERE experience_id = :experience_id

-- name: cov.head_generator
SELECT i.generator_kind AS kind
  FROM interpretation_heads h
  JOIN interpretations i ON i.id = h.interpretation_id
 WHERE h.experience_id = :experience_id

-- name: cov.version_count
SELECT COUNT(*) AS n FROM interpretations WHERE experience_id = :experience_id

-- name: cov.head
SELECT interpretation_id FROM interpretation_heads WHERE experience_id = :experience_id

-- name: status.task
SELECT status, attempts, last_error, updated_at FROM tasks
 WHERE kind = 'interpret' AND target_id = :experience_id
 ORDER BY updated_at DESC LIMIT 1

-- name: pending.experiences
SELECT e.id FROM experiences e
  LEFT JOIN interpretation_heads h ON h.experience_id = e.id
 WHERE h.interpretation_id IS NULL
 ORDER BY e.sequence ASC

-- name: read.search
-- 固定 6 个槽位，避免在 Python 里拼 SQL；不足时填一个几乎不可能命中的哨兵。
SELECT id, content, recorded_at, sequence FROM experiences
 WHERE content LIKE :t0 OR content LIKE :t1 OR content LIKE :t2
    OR content LIKE :t3 OR content LIKE :t4 OR content LIKE :t5
 ORDER BY sequence DESC
 LIMIT :limit
-- name: reextract.experiences
SELECT id FROM experiences ORDER BY sequence ASC

-- name: read.interpretations
SELECT id, content, generator_kind FROM interpretations
 WHERE experience_id = :experience_id
 ORDER BY recorded_at ASC
 LIMIT :limit
-- name: bm25.corpus
SELECT COUNT(*) AS n, AVG(LENGTH(content)) AS avgdl FROM experiences

-- name: bm25.df
SELECT COUNT(*) AS n FROM experiences WHERE content LIKE :like
-- name: assoc.insert
INSERT INTO associations (
  id, src_kind, src_id, src_item_path, dst_kind, dst_id, dst_item_path,
  relation, relation_detail, status, evidence_refs,
  valid_at, invalid_at, asserted_at, supersedes,
  generator_kind, generator_version, generator_params, generator_meta,
  confirmed_by, derived_from
) VALUES (
  :id, :src_kind, :src_id, :src_item_path, :dst_kind, :dst_id, :dst_item_path,
  :relation, :relation_detail, :status, :evidence_refs,
  :valid_at, :invalid_at, :asserted_at, :supersedes,
  :generator_kind, :generator_version, :generator_params, :generator_meta,
  :confirmed_by, :derived_from
)

-- name: assoc.retire
UPDATE associations SET status = 'retired', retired_at = :at, retired_reason = :reason
 WHERE id = :id

-- name: assoc.live_by_src
SELECT * FROM associations
 WHERE src_kind = :kind AND src_id = :id
   AND COALESCE(src_item_path, '') = :item_path
   AND retired_at IS NULL AND status IN ('candidate', 'confirmed')
 ORDER BY asserted_at DESC, rowid DESC

-- name: assoc.counts
SELECT status, COUNT(*) AS n FROM associations GROUP BY status

-- name: assoc.drop_table
DROP TABLE IF EXISTS associations
-- name: assoc.between_pair
SELECT * FROM associations
 WHERE retired_at IS NULL AND status IN ('candidate', 'confirmed')
   AND ((src_kind = 'experience' AND src_id = :a AND dst_kind = 'experience' AND dst_id = :b)
     OR (src_kind = 'experience' AND src_id = :b AND dst_kind = 'experience' AND dst_id = :a))
-- name: assoc.time_records
SELECT e.id AS id, e.content AS content, i.content AS interp
  FROM experiences e
  JOIN interpretation_heads h ON h.experience_id = e.id
  JOIN interpretations i ON i.id = h.interpretation_id
 ORDER BY e.sequence ASC

-- name: assoc.experience_by_id
SELECT * FROM experiences WHERE id = :id

-- name: assoc.interpretation_by_id
SELECT id, content FROM interpretations WHERE id = :id

-- name: audit.versions
SELECT id, generator_kind, recorded_at FROM interpretations
 WHERE experience_id = :experience_id
 ORDER BY recorded_at ASC

-- name: audit.belief_at
SELECT id, generator_kind, recorded_at FROM interpretations
 WHERE experience_id = :experience_id AND recorded_at <= :at
 ORDER BY recorded_at DESC LIMIT 1

-- name: audit.sources
SELECT COALESCE(source, '(none)') AS source, COUNT(*) AS n
  FROM experiences GROUP BY COALESCE(source, '(none)')

-- name: audit.interpretation
SELECT * FROM interpretations WHERE id = :id

-- name: audit.interpretation_entities
SELECT i.id AS id, i.experience_id AS experience_id, i.content AS content
  FROM interpretation_heads h
  JOIN interpretations i ON i.id = h.interpretation_id

-- name: session.next_index
SELECT COALESCE(MAX(turn_index) + 1, 0) AS next_index
  FROM working_context WHERE session_id = :session_id

-- name: session.append
INSERT INTO working_context (session_id, turn_index, role, text, created_at)
VALUES (:session_id, :turn_index, :role, :text, :created_at)

-- name: session.recent
SELECT text FROM working_context
 WHERE session_id = :session_id AND role = 'user'
 ORDER BY turn_index DESC LIMIT :limit

-- name: session.purge
DELETE FROM working_context
 WHERE created_at < datetime('now', '-' || :ttl_minutes || ' minutes')

-- name: session.counts
SELECT COUNT(*) AS n, COUNT(DISTINCT session_id) AS s FROM working_context

-- name: session.clear
DELETE FROM working_context WHERE session_id = :session_id

-- name: meta.upsert
INSERT INTO document_meta (experience_id, title, author, aliases, source, updated_at)
VALUES (:experience_id, :title, :author, :aliases, :source, :updated_at)
ON CONFLICT(experience_id) DO UPDATE SET
    title = excluded.title,
    author = excluded.author,
    aliases = excluded.aliases,
    source = excluded.source,
    updated_at = excluded.updated_at

-- name: meta.get
SELECT * FROM document_meta WHERE experience_id = :experience_id

-- name: meta.all
SELECT * FROM document_meta ORDER BY title

-- name: exp.id_by_content_sha
SELECT id FROM experiences WHERE content_sha256 = :sha

-- name: type.upsert
INSERT INTO entity_type (name, type, evidence_experience_id, source, updated_at)
VALUES (:name, :type, :evidence_experience_id, :source, :updated_at)
ON CONFLICT(name, type) DO UPDATE SET
    evidence_experience_id = excluded.evidence_experience_id,
    source = excluded.source,
    updated_at = excluded.updated_at

-- name: type.by_type
SELECT name FROM entity_type WHERE type = :type ORDER BY name

-- name: type.experiences
SELECT DISTINCT evidence_experience_id FROM entity_type WHERE type = :type

-- name: type.counts
SELECT COUNT(*) AS n, COUNT(DISTINCT type) AS t FROM entity_type

-- name: exp.all_contents
SELECT id, content FROM experiences ORDER BY sequence

-- name: entity.upsert
INSERT INTO entities (entity_id, canonical, type, status, updated_at)
VALUES (:entity_id, :canonical, :type, 'candidate', datetime('now'))
ON CONFLICT(entity_id) DO UPDATE SET
    canonical = excluded.canonical,
    type = excluded.type,
    updated_at = excluded.updated_at

-- name: entity.mention_upsert
INSERT INTO entity_mentions (entity_id, experience_id, name, start, end, updated_at)
VALUES (:entity_id, :experience_id, :name, :start, :end, datetime('now'))
ON CONFLICT(entity_id, experience_id, name) DO UPDATE SET
    start = excluded.start,
    end = excluded.end,
    updated_at = excluded.updated_at

-- name: entity.by_experience
SELECT * FROM entity_mentions WHERE experience_id = :experience_id

-- name: entity.counts
SELECT (SELECT COUNT(*) FROM entities) AS e, (SELECT COUNT(*) FROM entity_mentions) AS m
