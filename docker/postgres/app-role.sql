-- The app's own database role (security review M3). The postgres image's user stays the
-- superuser, for the container itself and for backups; the app and worker connect as this
-- role instead. It owns the app's database and everything in its public schema, so
-- migrations work, but it can't run programs, read server files or create roles.
--
-- Run as the superuser, connected to the app's database, after
--   SET thelist.app_user = '<role>';  SET thelist.app_password = '<password>';
-- (app-role.sh does this). Safe to run again: it creates only what is missing and hands
-- over only what the role doesn't own yet, then checks that nothing was missed.
DO $role$
DECLARE
    app text := current_setting('thelist.app_user', true);
    pw text := current_setting('thelist.app_password', true);
    app_oid oid;
    obj record;
    missed text;
BEGIN
    IF coalesce(app, '') = '' OR app = current_user THEN
        RAISE EXCEPTION 'thelist.app_user must name a role other than %', current_user;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = app) THEN
        EXECUTE format('CREATE ROLE %I LOGIN', app);
    END IF;
    EXECUTE format(
        'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS',
        app
    );
    IF coalesce(pw, '') <> '' THEN
        EXECUTE format('ALTER ROLE %I PASSWORD %L', app, pw);
    END IF;
    SELECT oid INTO app_oid FROM pg_roles WHERE rolname = app;

    EXECUTE format('ALTER DATABASE %I OWNER TO %I', current_database(), app);
    EXECUTE format('ALTER SCHEMA public OWNER TO %I', app);

    -- Tables and views first: sequences of identity and serial columns, and the tables'
    -- row types, move with them. Objects that belong to an extension are left alone.
    FOR obj IN
        SELECT c.oid::regclass AS name, c.relkind
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
           AND c.relowner <> app_oid
           AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                              AND d.objid = c.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('ALTER %s %s OWNER TO %I',
            CASE obj.relkind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW'
                             WHEN 'f' THEN 'FOREIGN TABLE' ELSE 'TABLE' END,
            obj.name, app);
    END LOOP;

    -- Sequences not tied to a column (those already moved with their table).
    FOR obj IN
        SELECT c.oid::regclass AS name
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public' AND c.relkind = 'S' AND c.relowner <> app_oid
           AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                              AND d.objid = c.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('ALTER SEQUENCE %s OWNER TO %I', obj.name, app);
    END LOOP;

    -- Functions, procedures and aggregates (procrastinate's job queue is mostly these).
    FOR obj IN
        SELECT p.oid::regprocedure AS name
          FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname = 'public' AND p.proowner <> app_oid
           AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                              AND d.objid = p.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('ALTER ROUTINE %s OWNER TO %I', obj.name, app);
    END LOOP;

    -- Enum, range, base and standalone composite types, and domains. A table's row type
    -- and every array type follow the type they belong to.
    FOR obj IN
        SELECT t.oid::regtype AS name, t.typtype
          FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
         WHERE n.nspname = 'public' AND t.typowner <> app_oid
           AND t.typtype IN ('e', 'r', 'b', 'c', 'd')
           AND (t.typrelid = 0 OR (SELECT relkind FROM pg_class WHERE oid = t.typrelid) = 'c')
           AND NOT EXISTS (SELECT FROM pg_type e WHERE e.typarray = t.oid)
           AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_type'::regclass
                              AND d.objid = t.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('ALTER %s %s OWNER TO %I',
            CASE obj.typtype WHEN 'd' THEN 'DOMAIN' ELSE 'TYPE' END, obj.name, app);
    END LOOP;

    -- Anything still owned by someone else would make a later migration fail at deploy.
    SELECT string_agg(name, ', ') INTO missed FROM (
        SELECT c.oid::regclass::text AS name
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public' AND c.relowner <> app_oid
           AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                              AND d.objid = c.oid AND d.deptype = 'e')
        UNION ALL
        SELECT p.oid::regprocedure::text
          FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname = 'public' AND p.proowner <> app_oid
           AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                              AND d.objid = p.oid AND d.deptype = 'e')
        UNION ALL
        SELECT t.oid::regtype::text
          FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
         WHERE n.nspname = 'public' AND t.typowner <> app_oid
           AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_type'::regclass
                              AND d.objid = t.oid AND d.deptype = 'e')
    ) AS left_over;
    IF missed IS NOT NULL THEN
        RAISE EXCEPTION 'still not owned by %: %', app, missed;
    END IF;
END
$role$;
