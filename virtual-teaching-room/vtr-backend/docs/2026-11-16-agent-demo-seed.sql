-- =====================================================================
-- 本机演示数据（可选，生产勿执行）
--
-- 作用：让 A0 的"建课"链路能真正跑通——
--   1. 给默认学校补一个院系，否则 POST /api/courses 会报"请选择开课院系"；
--   2. 建一个绑定该学校的演示教师，密码与 public-admin 相同，
--      用于登录 /workbench 与 /agent 验证教师身份下的权限。
-- =====================================================================

INSERT INTO school_department(school_id, name, sort_order, status)
SELECT 1, '计算机学院', 0, 'ACTIVE'
WHERE NOT EXISTS (
  SELECT 1 FROM school_department WHERE school_id = 1 AND name = '计算机学院'
);

INSERT INTO sys_user(
  created_at, is_deleted, username, password, email, nickname, role, status,
  school_id, identity_status, admin_scope_configured, admin_scope_all, admin_scope_unbound
)
SELECT NOW(6), b'0', 'demo-teacher@vtr.com', password, 'demo-teacher@vtr.com', '演示老师',
       'TEACHER', 'ACTIVE', 1, 'VERIFIED', b'1', b'0', b'0'
FROM sys_user
WHERE username = 'public-admin@vtr.com'
  AND NOT EXISTS (SELECT 1 FROM sys_user WHERE username = 'demo-teacher@vtr.com');
