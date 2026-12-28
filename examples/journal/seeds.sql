BEGIN;
INSERT INTO posts (title, body) VALUES ('The first frost', 'A thin layer of ice covered the edges of the pond. The reeds were still green.');
INSERT INTO comments (post_id, author, body) VALUES (last_insert_rowid(), 'Ada', 'The north shore froze a day earlier.');
INSERT INTO posts (title, body) VALUES ('After the rain', 'I counted **twelve** different leaves on the path to the lake.');
COMMIT;
