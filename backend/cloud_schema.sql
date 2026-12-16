-- Published content only. No drafts, jobs, original pages, revision logs or local accounts.
CREATE TABLE cloud_metadata (version INTEGER PRIMARY KEY CHECK(version=1));
CREATE TABLE users (
    username TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'teacher' CHECK(role='teacher'),
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
);
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username),
    csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL
);
CREATE INDEX sessions_expiry ON sessions(expires_at);
CREATE TABLE batches (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, source TEXT NOT NULL,
    created_at TEXT NOT NULL, is_exam INTEGER NOT NULL CHECK(is_exam IN (0,1))
);
CREATE TABLE upload_deletions (
    upload_id TEXT PRIMARY KEY REFERENCES batches(id), deleted_at TEXT NOT NULL
);
CREATE TABLE questions (
    id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches(id), number INTEGER NOT NULL,
    source TEXT NOT NULL, topic TEXT NOT NULL, difficulty TEXT NOT NULL,
    stem_html TEXT NOT NULL, figure_html TEXT NOT NULL DEFAULT '',
    answer_html TEXT NOT NULL, analysis_html TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status='已入库'), version INTEGER NOT NULL,
    paper_image TEXT GENERATED ALWAYS AS ('') VIRTUAL,
    UNIQUE(batch_id, number)
);
CREATE INDEX questions_by_source ON questions(source,difficulty,batch_id);
CREATE INDEX questions_by_difficulty ON questions(difficulty);
CREATE TABLE question_numbering (
    question_id TEXT PRIMARY KEY REFERENCES questions(id) ON DELETE CASCADE,
    data_json TEXT NOT NULL
);
CREATE TABLE tags (
    id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES tags(id),
    name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    description TEXT GENERATED ALWAYS AS ('') VIRTUAL
);
CREATE TABLE question_tags (
    question_id TEXT NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id), is_primary INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(question_id,tag_id)
);
CREATE INDEX question_tags_tag ON question_tags(tag_id,question_id);
CREATE UNIQUE INDEX one_primary_tag ON question_tags(question_id) WHERE is_primary=1;
CREATE TABLE question_assets (
    question_id TEXT NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    filename TEXT NOT NULL, PRIMARY KEY(question_id,filename)
);
CREATE INDEX assets_filename ON question_assets(filename);
