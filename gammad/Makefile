PROTO = wlr-gamma-control-unstable-v1
gammad: gammad.c $(PROTO)-client-protocol.h $(PROTO)-protocol.c
	cc -O2 -Wall -Wextra -o $@ gammad.c $(PROTO)-protocol.c -lwayland-client -lm
$(PROTO)-client-protocol.h: $(PROTO).xml
	wayland-scanner client-header $< $@
$(PROTO)-protocol.c: $(PROTO).xml
	wayland-scanner private-code $< $@
