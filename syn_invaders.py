#!/usr/bin/env python3
"""
syn_invaders.py - a full animated ASCII space-invaders game for Kali Linux.

No dependencies. Standard library only (curses + json + random + time).
Runs in any terminal that handles 80x24 or bigger.

  python3 syn_invaders.py            play
  python3 syn_invaders.py --selftest run headless logic checks (no terminal needed)
  python3 syn_invaders.py --bench    print an ASCII frame + tick timings (headless)

Controls
  <- -> or A D     move
  SPACE            fire
  P                pause
  M                toggle sound (terminal bell)
  Q                quit / back to title
  R                restart after game over
"""

import curses
import json
import os
import random
import sys
import time

TICK_HZ = 50
TICK_DT = 1.0 / TICK_HZ

INVADER_SPRITES = [
    ("/o\\", "\\o/"),
    ("-o-", "=o="),
    ("<o>", ">o<"),
]
INVADER_SCORE = [30, 20, 10]
INVADER_PITCH_MIN = 4
INVADER_PITCH_MAX = 8

PLAYER_SPRITE = "/^\\"
PLAYER_BULLET = "|"
ENEMY_BULLETS = ["*", "!", "v"]

UFO_SPRITE = "<===>"
UFO_SCORES = (50, 100, 150, 200)

BUNKER_ROWS = [
    "  #####  ",
    " ####### ",
    "#########",
    "###   ###",
    "##     ##",
]
BUNKER_CHAR = "\u2588"
BUNKER_FALLBACK = "#"

HIGH_SCORE_PATH = os.path.join(
    os.path.expanduser("~"), ".syn-invaders", "highscore.json")

C_DEFAULT = 0
C_GREEN = 1
C_CYAN = 2
C_YELLOW = 3
C_RED = 4
C_MAGENTA = 5
C_WHITE = 6
C_BLUE = 7


class Frame:
    def __init__(self, w, h):
        self.resize(w, h)

    def resize(self, w, h):
        self.w = max(1, w)
        self.h = max(1, h)
        self.ch = [[" "] * self.w for _ in range(self.h)]
        self.co = [[0] * self.w for _ in range(self.h)]
        self.prev = None

    def clear(self):
        for y in range(self.h):
            row = self.ch[y]
            crow = self.co[y]
            for x in range(self.w):
                row[x] = " "
                crow[x] = 0

    def put(self, x, y, text, color=0):
        if y < 0 or y >= self.h:
            return
        for i, c in enumerate(text):
            px = x + i
            if 0 <= px < self.w:
                self.ch[y][px] = c
                self.co[y][px] = color

    def text_center(self, y, text, color=0):
        self.put(max(0, (self.w - len(text)) // 2), y, text, color)

    def as_text(self):
        return "\n".join("".join(r) for r in self.ch)

    def render(self, scr, attrs):
        h = min(self.h, scr.getmaxyx()[0])
        w = min(self.w, scr.getmaxyx()[1])
        prev = self.prev
        for y in range(h):
            row = self.ch[y]
            crow = self.co[y]
            if prev is not None and prev[y][0] == row[:w] and prev[y][1] == crow[:w]:
                continue
            x = 0
            while x < w:
                c = crow[x]
                run = [row[x]]
                x2 = x + 1
                while x2 < w and crow[x2] == c:
                    run.append(row[x2])
                    x2 += 1
                s = "".join(run)
                try:
                    scr.addstr(y, x, s, attrs.get(c, 0))
                except curses.error:
                    pass
                x = x2
        self.prev = [(tuple(self.ch[y][:w]), tuple(self.co[y][:w])) for y in range(h)]
        scr.refresh()


class Bullet:
    __slots__ = ("x", "y", "vy", "char", "owner")

    def __init__(self, x, y, vy, char, owner):
        self.x = x
        self.y = y
        self.vy = vy
        self.char = char
        self.owner = owner


class Particle:
    __slots__ = ("x", "y", "vx", "vy", "char", "life", "color")

    def __init__(self, x, y, vx, vy, char, life, color):
        self.x = x
        self.y = y
        self.vx = vx
        self.vy = vy
        self.char = char
        self.life = life
        self.color = color


class Bunker:
    def __init__(self, x, y, block="\u2588"):
        self.x = x
        self.y = y
        self.block = block
        self.grid = [list(r) for r in BUNKER_ROWS]

    @property
    def w(self):
        return len(self.grid[0])

    @property
    def h(self):
        return len(self.grid)

    def solid(self, gx, gy):
        if 0 <= gy < self.h and 0 <= gx < self.w:
            return self.grid[gy][gx] == "#"
        return False

    def cells_left(self):
        return sum(r.count("#") for r in self.grid)

    def hit(self, gx, gy, radius=1):
        removed = False
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                if abs(dx) + abs(dy) > radius:
                    continue
                if self.solid(gx + dx, gy + dy):
                    self.grid[gy + dy][gx + dx] = " "
                    removed = True
        return removed


class Game:
    def __init__(self, w=80, h=24, seed=None, block="\u2588"):
        self.rng = random.Random(seed)
        self.block = block
        self.resize(w, h)
        self.state = "title"
        self.title_phase = 0.0
        self.sound = False
        self.events = []
        self.high = load_high_score()
        self.new_high = False
        self.reset(w, h)

    def resize(self, w, h):
        self.w = max(40, w)
        self.h = max(18, h)
        self.hud_y = 0
        self.play_top = 1
        self.play_bottom = self.h - 2
        if getattr(self, "invaders", None) is not None:
            self._reflow()

    def reset(self, w=None, h=None):
        if w is not None:
            self.w = max(40, w)
        if h is not None:
            self.h = max(18, h)
        self.hud_y = 0
        self.play_top = 1
        self.play_bottom = self.h - 2

        self.score = 0
        self.lives = 3
        self.wave = 1
        self.tick = 0
        self.state = "title"
        self.title_phase = 0.0
        self.new_high = False
        self.msg = ""
        self.msg_ticks = 0
        self.paused = False
        self.sound = getattr(self, "sound", False)
        self.events = []
        self.bullets = []
        self.particles = []
        self.bunkers = []
        self.ufo = None
        self.ufo_timer = 400
        self.fire_cool = 0
        self.respawn_ticks = 0
        self.wave_pause = 0
        self.stars = self._make_stars()

        self._build_wave(first=True)
        self._build_player()

    def _make_stars(self, n=None):
        n = n if n is not None else max(20, self.w // 3)
        return [[self.rng.randrange(self.w), self.rng.randrange(self.h),
                 self.rng.choice("..*+"), self.rng.randrange(1, 4)]
                for _ in range(n)]

    def _build_player(self):
        self.player_x = (self.w - len(PLAYER_SPRITE)) // 2
        self.player_y = self.play_bottom - 1
        self.target_x = self.player_x

    def _invader_geom(self):
        cols = min(11, max(5, (self.w - 6) // 5))
        pitch = min(INVADER_PITCH_MAX, max(INVADER_PITCH_MIN,
                                            (self.w - 8) // cols))
        return cols, pitch

    def _build_wave(self, first=False):
        cols, pitch = self._invader_geom()
        rows = 5 if self.wave == 1 else min(6, 4 + self.wave // 2)
        rows = min(rows, 5)
        self.cols = cols
        self.pitch = pitch
        self.formation_w = cols * pitch
        self.form_x = (self.w - self.formation_w) // 2
        self.form_y = self.play_top + 2 + min(4, (self.wave - 1))
        self.rows = rows
        self.invaders = []
        for r in range(rows):
            for c in range(cols):
                self.invaders.append([r, c, True])
        self.dir = 1
        self.step_ticks = self._step_interval()
        self.step_count = 0
        self.anim_frame = 0
        self.bullets = [b for b in self.bullets if b.owner == "player"]
        if not first:
            self._place_bunkers()

    def _place_bunkers(self):
        self.bunkers = []
        form_bottom = self.form_y + (self.rows - 1) * 2 + 1
        if self.player_y - form_bottom < 7:
            return
        n = max(2, min(4, self.w // 24))
        bw = len(BUNKER_ROWS[0])
        span = self.w - 2
        by = self.player_y - 6
        for i in range(n):
            cx = 1 + int((i + 0.5) * span / n) - bw // 2
            self.bunkers.append(Bunker(max(1, cx), by, getattr(self, "block", BUNKER_CHAR)))

    def _invader_xy(self, inv):
        r, c, _ = inv
        return (self.form_x + c * self.pitch, self.form_y + r * 2)

    def _alive_invaders(self):
        return [i for i in self.invaders if i[2]]

    def _step_interval(self):
        killed = self.cols * self.rows - len(self._alive_invaders())
        base = max(3, 16 - 2 * self.wave)
        return max(2, base - killed // 5)

    def emit(self, kind, **kw):
        self.events.append((kind, kw))

    def burst(self, x, y, color, n=10, chars="*+." ):
        for _ in range(n):
            self.particles.append(Particle(
                x, y,
                self.rng.uniform(-1.6, 1.6),
                self.rng.uniform(-0.9, 0.9),
                self.rng.choice(chars),
                self.rng.randrange(6, 14),
                color))

    def start(self):
        sound = self.sound
        self.reset(self.w, self.h)
        self.sound = sound
        self.state = "play"
        self._place_bunkers()
        self.msg = "WAVE 1"
        self.msg_ticks = 45

    def move(self, dx):
        if self.state != "play" or self.paused or self.respawn_ticks:
            return
        self.target_x = clamp(self.target_x + dx,
                              1, self.w - 1 - len(PLAYER_SPRITE))

    def fire(self):
        if self.state != "play" or self.paused or self.respawn_ticks:
            return False
        if self.fire_cool > 0:
            return False
        if any(b.owner == "player" for b in self.bullets):
            return False
        bx = self.player_x + len(PLAYER_SPRITE) // 2
        self.bullets.append(Bullet(bx, self.player_y - 1, -2,
                                   PLAYER_BULLET, "player"))
        self.fire_cool = 3
        self.emit("shoot")
        return True

    def toggle_pause(self):
        if self.state == "play":
            self.paused = not self.paused

    def update(self):
        self.tick += 1
        if self.state == "title":
            self.title_phase += 1.0
            self._drift_stars()
            return
        if self.state != "play" or self.paused:
            if self.state == "gameover":
                self._update_particles()
            return

        self._drift_stars()
        if self.msg_ticks > 0:
            self.msg_ticks -= 1
        if self.fire_cool > 0:
            self.fire_cool -= 1

        if self.wave_pause > 0:
            self.wave_pause -= 1
            self._update_particles()
            if self.wave_pause == 0:
                self.wave += 1
                self._build_wave()
                self.msg = "WAVE %d" % self.wave
                self.msg_ticks = 45
                self.emit("wave", wave=self.wave)
            return

        if self.respawn_ticks > 0:
            self.respawn_ticks -= 1
            self._update_particles()
            self._update_bullets()
            return

        self._move_player()
        self._move_formation()
        self._enemy_fire()
        self._update_bullets()
        self._update_ufo()
        self._update_particles()
        self._check_win()

    def _drift_stars(self):
        for s in self.stars:
            if self.tick % s[3] == 0:
                s[1] += 1
                if s[1] >= self.h:
                    s[1] = 0
                    s[0] = self.rng.randrange(self.w)

    def _move_player(self):
        if self.player_x < self.target_x:
            self.player_x = min(self.target_x, self.player_x + 2)
        elif self.player_x > self.target_x:
            self.player_x = max(self.target_x, self.player_x - 2)

    def _move_formation(self):
        alive = self._alive_invaders()
        if not alive:
            return
        if self.step_count % self.step_ticks:
            self.step_count += 1
            return
        self.step_count += 1
        self.anim_frame ^= 1

        xs = [self._invader_xy(i)[0] for i in alive]
        minx, maxx = min(xs), max(xs) + len(INVADER_SPRITES[0][0])
        if (self.dir > 0 and maxx + 1 > self.w - 1) or (self.dir < 0 and minx - 1 < 1):
            self.dir *= -1
            self.form_y += 1
        else:
            self.form_x += self.dir

        low = max(self._invader_xy(i)[1] for i in alive)
        if low >= self.player_y - 1:
            self._player_hit(fatal=True)

    def _enemy_fire(self):
        alive = self._alive_invaders()
        if not alive:
            return
        max_bullets = min(5, 1 + self.wave)
        if len([b for b in self.bullets if b.owner == "enemy"]) >= max_bullets:
            return
        chance = 0.012 + 0.004 * self.wave
        if self.rng.random() > chance:
            return
        cols = {}
        for inv in alive:
            r, c, _ = inv
            if c not in cols or r > cols[c][0]:
                cols[c] = (r, inv)
        r, inv = self.rng.choice(list(cols.values()))
        x, y = self._invader_xy(inv)
        self.bullets.append(Bullet(x + 1, y + 1, 1,
                                   self.rng.choice(ENEMY_BULLETS), "enemy"))

    def _update_bullets(self):
        kills = []
        for b in self.bullets:
            hit = False
            for _ in range(abs(b.vy)):
                if self._bullet_cell_hit(b):
                    hit = True
                    break
                b.y += 1 if b.vy > 0 else -1
                if b.y < self.play_top or b.y > self.play_bottom:
                    hit = True
                    break
            if not hit and self._bullet_cell_hit(b):
                hit = True
            if hit:
                kills.append(b)
        for b in kills:
            if b in self.bullets:
                self.bullets.remove(b)

    def _bullet_cell_hit(self, b):
        if b.owner == "player":
            return self._player_bullet_hit(b)
        return self._enemy_bullet_hit(b)

    def _player_bullet_hit(self, b):
        for inv in self.invaders:
            if not inv[2]:
                continue
            x, y = self._invader_xy(inv)
            if b.y == y and x <= b.x < x + 3:
                inv[2] = False
                pts = INVADER_SCORE[min(inv[0], 2)]
                self.score += pts
                self.burst(x + 1, y, C_GREEN, 9, "*+.")
                self.emit("kill")
                self.step_ticks = self._step_interval()
                return True
        if self.ufo:
            ux, uy, val = self.ufo
            if b.y == uy and ux <= b.x < ux + len(UFO_SPRITE):
                self.score += val
                self.burst(ux + 2, uy, C_MAGENTA, 16, "*+.#")
                self.emit("ufo")
                self.ufo = None
                return True
        for bk in self.bunkers:
            gx, gy = b.x - bk.x, b.y - bk.y
            if bk.solid(gx, gy):
                bk.hit(gx, gy, 1)
                self.burst(b.x, b.y, C_BLUE, 4, "*." )
                return True
        return False

    def _enemy_bullet_hit(self, b):
        if b.y == self.player_y and self.player_x <= b.x < self.player_x + len(PLAYER_SPRITE):
            self._player_hit()
            return True
        for bk in self.bunkers:
            gx, gy = b.x - bk.x, b.y - bk.y
            if bk.solid(gx, gy):
                bk.hit(gx, gy, 1)
                self.burst(b.x, b.y, C_BLUE, 4, "*." )
                return True
        return False

    def _player_hit(self, fatal=False):
        self.burst(self.player_x + 1, self.player_y, C_YELLOW, 22, "*+#")
        self.emit("death")
        self.lives -= 1
        self.bullets = [b for b in self.bullets if b.owner == "player"]
        if fatal:
            self.lives = 0
        if self.lives <= 0:
            self._game_over()
        else:
            self.respawn_ticks = 30
            self.msg = "LIFE LOST"
            self.msg_ticks = 40

    def _game_over(self):
        self.state = "gameover"
        self.msg = ""
        self.msg_ticks = 0
        if self.score > self.high:
            self.high = self.score
            self.new_high = True
            save_high_score(self.high)
        self.emit("gameover")

    def _update_ufo(self):
        if self.ufo:
            ux, uy, val = self.ufo
            ux += 2 if ux < self.w // 2 else -2
            if ux < -len(UFO_SPRITE) or ux > self.w:
                self.ufo = None
            else:
                self.ufo = (ux, uy, val)
        else:
            self.ufo_timer -= 1
            if self.ufo_timer <= 0:
                self.ufo_timer = self.rng.randrange(600, 1100)
                d = self.rng.choice((1, -1))
                ux = -len(UFO_SPRITE) if d > 0 else self.w
                self.ufo = (ux, self.play_top + 1, self.rng.choice(UFO_SCORES))

    def _update_particles(self):
        alive = []
        for p in self.particles:
            p.x += p.vx
            p.y += p.vy
            p.life -= 1
            p.vy += 0.06
            if p.life > 0 and self.play_top <= p.y < self.play_bottom + 1:
                alive.append(p)
        self.particles = alive

    def _check_win(self):
        if not self._alive_invaders():
            self.wave_pause = 35
            self.msg = "WAVE CLEARED"
            self.msg_ticks = 35
            self.emit("waveclear", wave=self.wave)


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


class Renderer:
    def __init__(self, game, block):
        self.game = game
        self.block = block

    def draw(self, fr):
        g = self.game
        fr.clear()
        self._stars(fr, dim=(g.state != "title"))
        if g.state == "title":
            self._title(fr)
        else:
            self._playfield(fr)
            self._hud(fr)
            if g.state == "gameover":
                self._gameover(fr)
            elif g.paused:
                self._center_box(fr, "PAUSED", "P to resume   Q to quit")
        if g.msg and g.msg_ticks > 0 and g.state == "play" and not g.paused:
            blink = (g.msg_ticks // 6) % 2 == 0
            if blink or g.msg.startswith("WAVE"):
                fr.text_center(max(g.play_top + 3, g.h // 2), g.msg, C_YELLOW)

    def _stars(self, fr, dim=False):
        for x, y, c, _s in self.game.stars:
            col = C_BLUE if dim else C_WHITE
            if 0 <= x < fr.w and 0 <= y < fr.h and fr.ch[y][x] == " ":
                fr.put(x, y, c, col)

    def _title(self, fr):
        g = self.game
        t = g.title_phase
        top = max(1, fr.h // 2 - 7)
        logo = [
            "  ____  __   __ _   _ ",
            " / ___| \\ \\ / /| \\ | |",
            " \\___ \\  \\ V / |  \\| |",
            "  ___) |  | |  | |\\  |",
            " |____/   |_|  |_| \\_|",
        ]
        reveal = min(len(logo[0]), int(t * 0.8))
        for i, line in enumerate(logo):
            fr.put(max(0, (fr.w - len(logo[0])) // 2), top + i,
                   line[:reveal], C_GREEN)
        sub = "== I N V A D E R S =="
        if t > 45:
            fr.text_center(top + 6, sub, C_CYAN)

        rowy = top + 9
        off = int(t // 6) % 9
        bounce = 1 if int(t // 12) % 2 else 0
        for c in range(5):
            for r in range(2):
                spr = INVADER_SPRITES[r][1 if int(t // 6) % 2 else 0]
                fr.put(max(1, fr.w // 2 - 16 + c * 7 + off % 3), rowy + r * 2 + bounce, spr,
                       C_GREEN if r == 0 else C_CYAN)

        if t > 60 and int(t // 15) % 2 == 0:
            fr.text_center(top + 14, "PRESS SPACE TO START", C_YELLOW)
        fr.text_center(min(fr.h - 4, top + 16), "arrows / A D move    SPACE fire    P pause    M sound    Q quit", C_WHITE)
        fr.text_center(min(fr.h - 3, top + 17), "high score: %d" % g.high, C_MAGENTA)
        fr.text_center(fr.h - 1, "no network, no deps. play fair: your own range.", C_BLUE)

    def _hud(self, fr):
        g = self.game
        fr.put(0, 0, "-" * fr.w, C_BLUE)
        left = "SCORE %05d" % g.score
        mid = "WAVE %d" % g.wave
        right = "HIGH %05d" % g.high
        fr.put(1, 0, left, C_GREEN)
        fr.put(max(len(left) + 2, (fr.w - len(mid)) // 2), 0, mid, C_CYAN)
        fr.put(max(len(left) + 2, fr.w - len(right) - 1), 0, right, C_MAGENTA)
        fr.put(0, fr.h - 1, "LIVES", C_BLUE)
        for i in range(min(g.lives, 6)):
            fr.put(7 + i * 4, fr.h - 1, "/^\\", C_YELLOW)
        hint = "M sound:%s   P pause   Q quit" % ("on" if g.sound else "off")
        if fr.w >= len(hint) + 26:
            fr.put(fr.w - len(hint) - 1, fr.h - 1, hint, C_BLUE)

    def _playfield(self, fr):
        g = self.game

        for bk in g.bunkers:
            for gy in range(bk.h):
                for gx in range(bk.w):
                    if bk.grid[gy][gx] != " ":
                        fr.put(bk.x + gx, bk.y + gy, self.block, C_BLUE)

        if g.state != "gameover" and g.respawn_ticks == 0 and g.lives > 0:
            fr.put(g.player_x, g.player_y, PLAYER_SPRITE, C_GREEN)

        for inv in g.invaders:
            if not inv[2]:
                continue
            x, y = g._invader_xy(inv)
            kind = INVADER_SPRITES[min(inv[0], 2)]
            fr.put(x, y, kind[g.anim_frame], C_GREEN if inv[0] == 0 else C_CYAN)

        if g.ufo:
            ux, uy, _ = g.ufo
            fr.put(ux, uy, UFO_SPRITE, C_MAGENTA)

        for b in g.bullets:
            fr.put(b.x, b.y, b.char, C_YELLOW if b.owner == "player" else C_RED)

        for p in g.particles:
            fr.put(int(p.x), int(p.y), p.char, p.color)

    def _center_box(self, fr, title, sub):
        w = max(len(title), len(sub)) + 10
        y0 = fr.h // 2 - 3
        x0 = (fr.w - w) // 2
        for yy in range(3):
            fr.put(x0, y0 + yy, " " * w, C_BLUE)
        fr.put(x0, y0 - 1, "+" + "-" * (w - 2) + "+", C_BLUE)
        fr.put(x0, y0 + 3, "+" + "-" * (w - 2) + "+", C_BLUE)
        for yy in range(3):
            fr.put(x0, y0 + yy, "|", C_BLUE)
            fr.put(x0 + w - 1, y0 + yy, "|", C_BLUE)
        fr.put(x0 + (w - len(title)) // 2, y0 + 0, title, C_YELLOW)
        fr.put(x0 + (w - len(sub)) // 2, y0 + 2, sub, C_WHITE)

    def _gameover(self, fr):
        g = self.game
        self._center_box(fr, "GAME OVER",
                         "R restart    Q title")
        fr.text_center(fr.h // 2 + 5, "score %d%s" % (
            g.score, "   NEW HIGH" if g.new_high else ""),
            C_YELLOW if g.new_high else C_WHITE)


def load_high_score():
    try:
        with open(HIGH_SCORE_PATH) as f:
            d = json.load(f)
        return int(d.get("high", 0))
    except (OSError, ValueError, TypeError):
        return 0


def save_high_score(v):
    try:
        os.makedirs(os.path.dirname(HIGH_SCORE_PATH), exist_ok=True)
        with open(HIGH_SCORE_PATH, "w") as f:
            json.dump({"high": int(v)}, f)
    except OSError:
        pass


def init_colors():
    attrs = {0: curses.A_NORMAL}
    if not curses.has_colors():
        return attrs
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    spec = [
        (C_GREEN, curses.COLOR_GREEN),
        (C_CYAN, curses.COLOR_CYAN),
        (C_YELLOW, curses.COLOR_YELLOW),
        (C_RED, curses.COLOR_RED),
        (C_MAGENTA, curses.COLOR_MAGENTA),
        (C_WHITE, curses.COLOR_WHITE),
        (C_BLUE, curses.COLOR_BLUE),
    ]
    for cid, c in spec:
        try:
            curses.init_pair(cid, c, bg)
            attrs[cid] = curses.color_pair(cid)
        except curses.error:
            attrs[cid] = curses.A_NORMAL
    return attrs


def main(scr):
    curses.curs_set(0)
    scr.nodelay(True)
    scr.keypad(True)
    attrs = init_colors()
    h, w = scr.getmaxyx()
    block = BUNKER_FALLBACK if "--ascii" in sys.argv else BUNKER_CHAR

    game = Game(w, h, block=block)
    fr = Frame(w, h)
    rend = Renderer(game, block)

    last = time.monotonic()
    acc = 0.0
    while True:
        now = time.monotonic()
        dt = now - last
        last = now
        if dt > 0.25:
            dt = 0.25
        acc += dt

        while True:
            try:
                k = scr.getch()
            except curses.error:
                k = -1
            if k == -1:
                break
            if k in (ord("q"), ord("Q"), 27):
                if game.state == "play":
                    game.state = "title"
                elif game.state == "gameover":
                    game.state = "title"
                else:
                    return
            elif game.state == "title":
                if k in (ord(" "), ord("\n"), curses.KEY_ENTER, 10):
                    game.start()
            elif game.state == "gameover":
                if k in (ord("r"), ord("R")):
                    game.start()
                elif k in (ord(" "), ord("\n"), curses.KEY_ENTER, 10):
                    game.state = "title"
            else:
                if k in (curses.KEY_LEFT, ord("a"), ord("A"), ord("h")):
                    game.move(-1)
                elif k in (curses.KEY_RIGHT, ord("d"), ord("D"), ord("l")):
                    game.move(1)
                elif k == ord(" "):
                    game.fire()
                elif k in (ord("p"), ord("P")):
                    game.toggle_pause()
                elif k in (ord("m"), ord("M")):
                    game.sound = not game.sound
            if k in (curses.KEY_RESIZE,):
                h, w = scr.getmaxyx()
                fr.resize(w, h)
                game.resize(w, h)

        h, w = scr.getmaxyx()
        if (h, w) != (fr.h, fr.w):
            fr.resize(w, h)
            game.resize(w, h)

        steps = 0
        while acc >= TICK_DT and steps < 5:
            game.update()
            acc -= TICK_DT
            steps += 1

        for ev, kw in game.events:
            if ev in ("shoot", "kill", "ufo", "death", "gameover", "waveclear", "wave"):
                if game.sound:
                    try:
                        curses.beep()
                    except curses.error:
                        pass
        game.events.clear()

        rend.draw(fr)
        fr.render(scr, attrs)

        spent = time.monotonic() - now
        time.sleep(max(0.0, TICK_DT - spent))


def run():
    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        pass


def selftest(verbose=True):
    fails = []

    def check(name, cond, extra=""):
        if verbose:
            print(("PASS  " if cond else "FAIL  ") + name + (("  " + str(extra)) if extra else ""))
        if not cond:
            fails.append(name)

    g = Game(80, 24, seed=1)
    check("field trimmed", g.play_top == 1 and g.play_bottom == g.h - 2)
    check("invaders built", len(g.invaders) == g.cols * g.rows)
    check("invaders inside field",
          all(0 < g._invader_xy(i)[0] < g.w - 3 for i in g.invaders))
    check("player above the strip", g.player_y == g.play_bottom - 1 == g.h - 3)

    g.start()
    check("start sets play", g.state == "play")
    x0 = g.player_x
    g.move(5)
    for _ in range(10):
        g.update()
    check("player moves right", g.player_x > x0)

    n_before = len(g.bullets)
    fired = g.fire()
    check("fire accepted", fired and len(g.bullets) == n_before + 1)
    check("second shot blocked", not g.fire())

    g2 = Game(80, 24, seed=7)
    g2.start()
    inv = [i for i in g2._alive_invaders() if i[0] == g2.rows - 1][0]
    ix, iy = g2._invader_xy(inv)
    g2.bullets = [Bullet(ix + 1, iy + 2, -2, PLAYER_BULLET, "player")]
    g2.fire_cool = 0
    score0 = g2.score
    for _ in range(6):
        g2.update()
    check("bullet kills invader", not inv[2])
    check("score increased", g2.score > score0, g2.score - score0)
    check("kill spawns particles", len(g2.particles) > 0)

    g3 = Game(80, 24, seed=3)
    g3.start()
    bk = g3.bunkers[0]
    before = bk.cells_left()
    g3.bullets = [Bullet(bk.x + 1, bk.y - 1, 1, "*", "enemy")]
    for _ in range(2):
        g3.update()
    after = bk.cells_left()
    check("bunker erodes", after < before, "%d -> %d" % (before, after))

    g4 = Game(80, 24, seed=11)
    g4.start()
    g4.player_x = 30
    g4.target_x = 30
    for life in (3, 2, 1):
        g4.respawn_ticks = 0
        g4.bullets = [Bullet(31, g4.player_y, 1, "*", "enemy")]
        g4.update()
        check("life lost (%d left)" % (life - 1), g4.lives == life - 1)
    check("game over at zero", g4.state == "gameover", g4.state)

    g5 = Game(80, 24, seed=13)
    g5.start()
    for i in g5.invaders:
        i[2] = False
    g5.update()
    check("wave clear detected", g5.wave_pause > 0)
    for _ in range(40):
        g5.update()
    check("wave advanced", g5.wave == 2, g5.wave)
    check("wave 2 has invaders", len(g5._alive_invaders()) > 0)
    check("wave 2 faster", g5.step_ticks <= 16)

    g6 = Game(80, 24, seed=17)
    g6.start()
    y0 = g6.form_y
    ok_bounds = True
    for _ in range(600):
        g6.update()
        alive = g6._alive_invaders()
        if not alive:
            break
        for inv in alive:
            x, y = g6._invader_xy(inv)
            if x < 0 or x + 3 > g6.w:
                ok_bounds = False
    check("formation never leaves field", ok_bounds)
    check("formation descended", g6.form_y > y0 or g6.state == "gameover")

    g7 = Game(80, 24, seed=23)
    g7.start()
    rng = random.Random(99)
    crash = None
    try:
        for i in range(6000):
            r = rng.random()
            if r < 0.10:
                g7.move(-1)
            elif r < 0.20:
                g7.move(1)
            elif r < 0.30:
                g7.fire()
            g7.update()
            if g7.state == "gameover" and i % 50 == 0:
                g7.start()
            if len(g7.bullets) > 60 or len(g7.particles) > 900 or g7.lives < 0:
                raise AssertionError("entity leak at tick %d" % i)
            for b in g7.bullets:
                if not (0 <= b.y < g7.h + 4):
                    raise AssertionError("bullet out of range")
    except Exception as e:
        crash = "%s: %s" % (type(e).__name__, e)
    check("6000-tick soak clean", crash is None, crash)
    check("score non-negative", g7.score >= 0)

    small = Game(40, 18, seed=2)
    small.start()
    fr = Frame(40, 18)
    rend = Renderer(small, BUNKER_CHAR)
    ok = True
    for _ in range(60):
        small.update()
        try:
            rend.draw(fr)
        except Exception as e:
            ok = False
            check("40x18 render", False, "%s: %s" % (type(e).__name__, e))
            break
    check("40x18 render", ok)
    check("40x18 text width", all(len(r) == 40 for r in fr.as_text().split("\n")))

    g8 = Game(80, 24, seed=5)
    g8.start()
    fr8 = Frame(80, 24)
    r8 = Renderer(g8, BUNKER_FALLBACK)
    seen = {}
    for _ in range(120):
        g8.update()
        r8.draw(fr8)
        seen[len(fr8.as_text())] = True
    check("frame is rectangular", len(seen) == 1)
    check("frame ascii", all(ord(c) < 128 for c in fr8.as_text()))
    g8.state = "gameover"
    r8.draw(fr8)
    check("gameover overlay draws", "GAME OVER" in fr8.as_text())
    g8.state = "title"
    g8.title_phase = 120.0
    r8.draw(fr8)
    check("title draws", "N V A D E R S" in fr8.as_text() or "INVADERS" in fr8.as_text())

    global HIGH_SCORE_PATH
    old = HIGH_SCORE_PATH
    HIGH_SCORE_PATH = os.path.join("/tmp", ".syn-invaders-test.json")
    try:
        save_high_score(4242)
        check("high score persists", load_high_score() == 4242)
    finally:
        try:
            os.unlink(HIGH_SCORE_PATH)
        except OSError:
            pass
        HIGH_SCORE_PATH = old

    print()
    if fails:
        print("FAILED: %d check(s)" % len(fails))
        for f in fails:
            print("  -", f)
        return 1
    print("all checks passed")
    return 0


def bench(frames=90):
    g = Game(80, 24, seed=42)
    g.start()
    fr = Frame(80, 24)
    rend = Renderer(g, BUNKER_FALLBACK)
    t0 = time.perf_counter()
    for _ in range(frames):
        g.move(random.choice((-1, 0, 0, 1)))
        g.fire()
        g.update()
        rend.draw(fr)
    dt = (time.perf_counter() - t0) / frames
    print("ticks: %d   %.3f ms per tick (sim+draw)   budget %.2f ms" %
          (frames, dt * 1000, TICK_DT * 1000))
    print("score %d  wave %d  lives %d  bullets %d  particles %d" %
          (g.score, g.wave, g.lives, len(g.bullets), len(g.particles)))
    print(fr.as_text())
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    elif "--bench" in sys.argv:
        sys.exit(bench())
    else:
        run()
