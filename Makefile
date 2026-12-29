ifneq ($(wildcard .blood/bin/blood),)
BLOOD ?= $(CURDIR)/.blood/bin/blood
export PATH := $(CURDIR)/.blood/bin:$(PATH)
endif

BLOOD ?= blood
SOURCES := $(wildcard *.blood)

.PHONY: all test check site dist test-examples test-production test-postgres test-libpq test-replica test-shards test-clusters test-reload gateway
all: leaves

leaves: $(SOURCES)
	$(BLOOD) build -o leaves

check:
	$(BLOOD) check
	$(BLOOD) lint
	$(BLOOD) test

test: check leaves
	python3 tests/integration.py

test-reload: leaves
	python3 tests/reload.py

test-libpq: leaves gateway
	python3 tests/libpq.py

test-replica: leaves gateway
	python3 tests/replica.py

test-shards: leaves gateway
	python3 tests/shards.py

test-clusters: leaves gateway
	python3 tests/clusters.py

test-postgres: leaves
	python3 tests/postgres.py

test-examples: leaves
	python3 tests/examples.py

gateway:
	cd gateway && go build -o ../leaves-gateway .

test-production: leaves gateway
	cd gateway && go vet ./...
	python3 tests/examples.py --production

dist:
	python3 scripts/package.py

site:
	python3 -m http.server 8000 --bind 127.0.0.1 --directory site
