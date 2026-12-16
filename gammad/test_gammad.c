// Exercise the daemon's state reader and ramps without owning a Wayland output.
#define main gammad_main
#include "gammad.c"
#undef main
#include <assert.h>

static void save(const char *path, const char *contents) {
    FILE *f = fopen(path, "w");
    assert(f);
    assert(fputs(contents, f) >= 0);
    assert(fclose(f) == 0);
}

int main(void) {
    char dir[] = "/tmp/gammad-test-XXXXXX";
    assert(mkdtemp(dir));
    snprintf(state_path, sizeof state_path, "%s/state", dir);
    snprintf(gammastep_config, sizeof gammastep_config, "%s/config.ini", dir);
    save(gammastep_config, "[general]\ntemp-day=6200\ntemp-night = 3500\n");
    save(state_path, "invert.HDMI-A-1=0\nauto.HDMI-A-1=0\ntemp-night.HDMI-A-1=3000\n"
                     "dim.HDMI-A-1=0.5\nbrightness.HDMI-A-1=70\nbrightness.eDP-1=50\n"
                     "invert=1\nauto=1\ngamma=1.2\ndim=0.9\n");
    struct output panel = {.connector = "eDP-1"};
    struct output hdmi = {.connector = "HDMI-A-1", .next = &panel};
    outputs = &panel;
    load_settings();
    assert(panel.brightness == 1 && panel.settings.invert && panel.settings.autotemp);
    assert(panel.settings.day == 6200 && panel.settings.night == 3500);
    panel.schedule = (struct schedule){.ok = 1, .temperature = 3500, .brightness = 1};
    uint16_t before[9], after[9], external[9];
    fill_ramp(&panel, before, 3);
    assert(before[0] > before[6] && before[2] == 0);  // warm and inverted

    outputs = &hdmi;  // reconnect
    load_settings();
    assert(hdmi.settings.day == 6200 && hdmi.settings.night == 3000);
    assert(!hdmi.settings.invert && !hdmi.settings.autotemp && hdmi.settings.gamma == 1.2);
    fill_ramp(&hdmi, external, 3);
    assert(external[0] == 0 && external[2] == 22937);  // 70% times 50%
    assert(external[2] == external[8]);  // neutral white
    fill_ramp(&panel, after, 3);
    assert(!memcmp(before, after, sizeof before));

    save(state_path, "contrast=1.1\ncontrast.HDMI-A-1=2\ngamma.HDMI-A-1=nan\n"
                     "gamma=1.3\ntemperature=4000\n");
    load_settings();
    assert(hdmi.follow_backlight && !panel.follow_backlight);
    assert(hdmi.settings.contrast == 1.5 && panel.settings.contrast == 1.1);
    assert(hdmi.settings.gamma == 1.3 && hdmi.settings.temperature == 4000);
    assert(hdmi.settings.night == 3500 && hdmi.settings.dim == 1);

    save(state_path, "brightness.DP-1=63\nmain.DP-1=1\n");
    load_settings();
    assert(hdmi.brightness == 0.63 && !hdmi.follow_backlight);
    unlink(state_path);
    unlink(gammastep_config);
    rmdir(dir);
    return 0;
}
