USE business_matrix;

SELECT u.id, u.email, r.name AS role_name
FROM users u
JOIN roles r ON r.id = u.role_id
WHERE r.name = 'user';

USE business_matrix;

DELETE u
FROM users u
JOIN roles r ON r.id = u.role_id
WHERE r.name = 'user';
DELETE FROM email_otp_verification WHERE user_id IS NULL;