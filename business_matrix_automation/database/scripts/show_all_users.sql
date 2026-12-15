USE business_matrix;

SELECT
    u.id,
    u.email,
    u.full_name,
    r.name AS role_name,
    r.display_name AS role_label,
    u.is_active,
    u.is_email_verified,
    u.assigned_scope,
    u.last_login_at,
    u.created_at
FROM users u
JOIN roles r ON r.id = u.role_id
WHERE r.name IN ('user', 'admin', 'super_admin')
ORDER BY FIELD(r.name, 'super_admin', 'admin', 'user'), u.id DESC;