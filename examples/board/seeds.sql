BEGIN;
INSERT INTO projects(name) VALUES ('Field guide');
INSERT INTO tasks(title, project_id, done) SELECT 'Draw the cover', id, 1 FROM projects WHERE name='Field guide';
INSERT INTO tasks(title, project_id, done) SELECT 'Proofread the index', id, 0 FROM projects WHERE name='Field guide';
COMMIT;
