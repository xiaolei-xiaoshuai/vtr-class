-- =====================================================================
-- 教师工作台并入 VTR：数据库变更（2026-11-16）
--
-- 说明：
--   1. teacher_workbench_state 由 Hibernate ddl-auto=update 自动创建；
--      本文件保留等价 DDL，便于生产环境手工建表或审阅。
--   2. ai_agent_artifact 新增的 3 列也会被自动添加，但 Hibernate 不会把
--      既有的 course_id NOT NULL 放宽为 NULL，因此必须手工执行 ALTER。
-- =====================================================================

CREATE TABLE IF NOT EXISTS teacher_workbench_state (
  id            BIGINT PRIMARY KEY AUTO_INCREMENT,
  teacher_id    BIGINT       NOT NULL,
  version       INT          NOT NULL DEFAULT 0,
  state_json    LONGTEXT     NOT NULL,
  schema_ver    INT          NOT NULL DEFAULT 2,
  migrated_from VARCHAR(32)  NULL,
  created_at    DATETIME     NOT NULL,
  updated_at    DATETIME     NOT NULL,
  UNIQUE KEY uk_wb_teacher (teacher_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4;

-- 产物表：允许非课程域产物（工作台教案等），并记录来源与范围。
ALTER TABLE ai_agent_artifact
  MODIFY course_id BIGINT NULL,
  ADD COLUMN source_module VARCHAR(32)  NOT NULL DEFAULT 'COURSE',
  ADD COLUMN spec_id       VARCHAR(64)  NULL,
  ADD COLUMN scope_json    VARCHAR(1024) NULL,
  ADD INDEX idx_ai_artifact_scope (source_module, created_by);
