PROTO = wlr-gamma-control-unstable-v1
gammad: gammad.c $(PROTO)-client-protocol.h $(PROTO)-protocol.c
	cc -O2 -Wall -Wextra -o $@ gammad.c $(PROTO)-protocol.c -lwayland-client -lm
$(PROTO)-client-protocol.h: $(PROTO).xml
	wayland-scanner client-header $< $@
$(PROTO)-protocol.c: $(PROTO).xml
	wayland-scanner private-code $< $@

.PHONY: check
check: gammad
	@set -e; testbin=$$(mktemp); trap 'rm -f "$$testbin"' EXIT; \
	cc -O2 -Wall -Wextra -o "$$testbin" test_gammad.c $(PROTO)-protocol.c -lwayland-client -lm; \
	"$$testbin"
