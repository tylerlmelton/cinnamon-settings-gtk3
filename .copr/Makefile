.PHONY: srpm

NAME := cinnamon-settings-modern
SPEC := $(NAME).spec
VERSION := $(shell awk '/^Version:/ {print $$2; exit}' $(SPEC))
TOPDIR := $(CURDIR)/build/rpmbuild
TARBALL := $(TOPDIR)/SOURCES/$(NAME)-$(VERSION).tar.gz

srpm:
	mkdir -p $(TOPDIR)/BUILD $(TOPDIR)/RPMS $(TOPDIR)/SOURCES $(TOPDIR)/SPECS $(TOPDIR)/SRPMS $(outdir)
	tar --exclude='.git' --exclude='build' --exclude='dist' --exclude='__pycache__' \
	    --transform 's,^\.,$(NAME)-$(VERSION),' \
	    -czf $(TARBALL) .
	cp $(SPEC) $(TOPDIR)/SPECS/
	rpmbuild --define "_topdir $(TOPDIR)" -bs $(TOPDIR)/SPECS/$(SPEC)
	cp $(TOPDIR)/SRPMS/$(NAME)-$(VERSION)-*.src.rpm $(outdir)/
