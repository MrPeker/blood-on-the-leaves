ifneq ($(wildcard .blood/bin/blood),)
BLOOD ?= $(CURDIR)/.blood/bin/blood
export PATH := $(CURDIR)/.blood/bin:$(PATH)
endif

BLOOD ?= blood
SOURCES := $(wildcard *.blood)
ARCHIVE := site/leaves-0.3.0.zip

.PHONY: all test check site dist test-examples
all: leaves

leaves: $(SOURCES)
	$(BLOOD) build -o leaves

check:
	$(BLOOD) check
	$(BLOOD) lint
	$(BLOOD) test

test: check leaves
	python3 tests/integration.py

test-examples: leaves
	python3 tests/examples.py

dist: $(ARCHIVE)

$(ARCHIVE): $(SOURCES) .gitignore README.md Makefile $(wildcard tests/*.py examples/*.sh examples/*/*.sql examples/*/*.md examples/*/*.css examples/*/*.in) scripts/package.py $(wildcard site/*.html site/*.js site/*.css site/*.webp)
	python3 scripts/package.py

site: dist
	python3 -m http.server 8000 --bind 127.0.0.1 --directory site
