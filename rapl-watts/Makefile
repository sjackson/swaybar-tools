# sudo make -C rapl-watts install
LIBEXEC = /usr/local/libexec
UNITDIR = /etc/systemd/system

install:
	install -Dm755 rapl-watts.py $(LIBEXEC)/rapl-watts
	install -Dm644 rapl-watts.service $(UNITDIR)/rapl-watts.service
	systemctl daemon-reload
	systemctl enable --now rapl-watts.service
	systemctl restart rapl-watts.service

uninstall:
	-systemctl disable --now rapl-watts.service
	rm -f $(LIBEXEC)/rapl-watts $(UNITDIR)/rapl-watts.service
	systemctl daemon-reload

.PHONY: install uninstall
