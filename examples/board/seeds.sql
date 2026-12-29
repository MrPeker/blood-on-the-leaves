BEGIN;
INSERT INTO projects(name) VALUES ('Field guide');
INSERT INTO briefs(project_id, summary) SELECT id, 'Prepare the illustrated guide for print.' FROM projects WHERE name='Field guide';
INSERT INTO tasks(title, project_id, done) SELECT 'Draw the cover', id, TRUE FROM projects WHERE name='Field guide';
INSERT INTO tasks(title, project_id, done) SELECT 'Proofread the index', id, FALSE FROM projects WHERE name='Field guide';
INSERT INTO notes(subject_type, subject_id, body) SELECT 'Project', id, 'Check the margins' FROM projects WHERE name='Field guide';
INSERT INTO notes(subject_type, subject_id, body) SELECT 'Task', id, 'Use blue ink' FROM tasks WHERE title='Draw the cover';
INSERT INTO ideas(title) VALUES ('Plan a pocket edition');
COMMIT;
