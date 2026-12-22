\getenv password POSTGRES_PASSWORD
CREATE ROLE opsguard LOGIN PASSWORD :'password';
ALTER DATABASE opsguard OWNER TO opsguard;
-- Administration stays on the container's trusted local socket.
ALTER ROLE postgres PASSWORD NULL;
