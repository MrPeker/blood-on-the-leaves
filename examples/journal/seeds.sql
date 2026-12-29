BEGIN;
INSERT INTO mastheads(title) VALUES ('Field journal');
INSERT INTO posts (title, body) VALUES ('The first frost', 'A thin layer of ice covered the edges of the pond. The reeds were still green.');
INSERT INTO locations (post_id, place) SELECT id, 'Reed pond' FROM posts WHERE title='The first frost';
INSERT INTO comments (post_id, author, body) SELECT id, 'Ada', 'The north shore froze a day earlier.' FROM posts WHERE title='The first frost';
INSERT INTO posts (title, body) VALUES ('After the rain', 'I counted **twelve** different leaves on the path to the lake.');
INSERT INTO labels(subject_type, subject_id, name) SELECT 'Post', id, 'Winter walk' FROM posts WHERE title='The first frost';
INSERT INTO labels(subject_type, subject_id, name) SELECT 'Comment', id, 'Shore report' FROM comments WHERE author='Ada';
COMMIT;
