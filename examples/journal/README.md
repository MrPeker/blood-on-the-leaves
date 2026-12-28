# Field journal

An example application for [Blood on the Leaves](https://leaves.mrpeker.com/). Install [Blood 0.0.26](https://blood-lang.org/) and build the [Leaves CLI](https://github.com/MrPeker/blood-on-the-leaves). Add both commands to PATH.

Run these commands from this directory. Seed a new database once.

```sh
leaves test
leaves db:seed
leaves server
```

Open [the journal](http://127.0.0.1:3000/read). Create a post. Use the entry number as the post ID when you add a comment. Return to the journal to see the latest 20 entries and their comments.

Search posts from [the collection page](http://127.0.0.1:3000/posts) or request JSON.

```sh
curl 'http://127.0.0.1:3000/posts?q=frost&sort=title'
```

Edit `app/controllers/read_page.blood` to change the feed. The comments model has a foreign key to the posts table.

Use local test data only. The server listens on loopback. The default configuration lets any local client change data.
