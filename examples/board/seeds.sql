BEGIN;
INSERT INTO projects(name) VALUES ('Field guide');
INSERT INTO briefs(project_id, summary) SELECT id, 'Prepare the illustrated guide for print.' FROM projects WHERE name='Field guide';
INSERT INTO tasks(title, project_id, done) SELECT 'Draw the cover', id, TRUE FROM projects WHERE name='Field guide';
INSERT INTO tasks(title, project_id, done) SELECT 'Proofread the index', id, FALSE FROM projects WHERE name='Field guide';
COMMIT;
