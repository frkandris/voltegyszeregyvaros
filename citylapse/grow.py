"""Egy ház kinövésének paraméterei egy helyen (Fowler/Google k24 #3, k23 #6).

A „scene.json-sor → building_z / lid_shown kulcsok” szótárat korábban három hívó (plan_check
check_wall_first, check_yard_under_house, tools/grow_measure) kézzel építette; kettő kihagyta a
`wall`, `regrow`, `sink` kulcsot, így az elhagyott és az újjáépülő háznál mást számolt. Külön
modul, mert a timeline a .blend-be ágyazott (blender_contract.EMBEDDED_MODULES), a style és a
roofs nem."""

import math
from dataclasses import dataclass

from .formulas import WALL_FIRST_M
from .roofs import growth_top
from .style import massing
from .timeline import building_z, grow_times, lid_shown, rises, solid_factor


@dataclass(frozen=True)
class GrowRow:
    """Egy ültetett (terrain.seat_buildings) ház kinövése. A `top` a roofs.growth_top (az eresz,
    eresz nélkül a háló teteje), a Blender `eave` attribútuma is ez; a `slope_top` a lejtő felső
    pontja a talp fölött (a node `slope_top` attribútuma)."""

    base: float
    height: float
    top: float
    slope_top: float
    rise: bool
    times: dict  # timeline.grow_times

    @classmethod
    def from_row(cls, b: dict) -> "GrowRow":
        # a háló teljes magassága, mint a Blender `tall`-ja: templomnál a toronysisak csúcsa
        # (Codex k24-2 #1: a hajó magassága 18,3 m volt a Szent Jánosnál a háló 36,1 m-e helyett)
        top = growth_top(b)
        return cls(base=b["base_z"], height=max(massing(b)[0], top - b["base_z"]), top=top,
                   slope_top=b.get("slope_top", b.get("plinth", 0.0)), rise=rises(b),
                   times=grow_times(b))

    def solid(self, now: float) -> float:
        """solid_factor: 0,001 alatt a ház még nincs meg (a Grow node törli)."""
        return solid_factor(now, **self.times)

    def z(self, z: float, now: float) -> float:
        """building_z: a `z` magasságú csúcs a `now` évben."""
        return building_z(z, now=now, base=self.base, height=self.height, rise=self.rise,
                          eave=self.top, **self.times)

    def peak(self, now: float) -> float:
        """A ház legmagasabb pontja (a háló teteje: templomnál a toronysisak csúcsa) a `now` évben,
        a renderrel közös kinövés szerint (TikTok-k2 Codex re-review R2: a plan_check téma-mérése a
        nyers `height`-et vetítette, a massing, a torony és az eresz nélkül)."""
        return self.z(self.base + self.height, now)

    def full_top(self) -> float:
        """A kész ház legmagasabb pontja (a `peak` a teljes kinövés után; review Fowler 9: a
        plan_check eddig egy távoli évvel, 1e6-tal kérdezte le)."""
        return self.base + self.height

    def wall_top(self, now: float) -> float:
        """A fal teteje (az eresz csúcsa) a `now` évben."""
        return self.z(self.top, now)

    def lid(self, now: float) -> bool:
        """lid_shown: látszanak-e a tetőlapok."""
        return lid_shown(now=now, base=self.base, height=self.height, rise=self.rise,
                         eave=self.top, slope_top=self.slope_top, **self.times)

    def lid_wall_floor(self) -> float:
        """#452, zárt alak: a fal tetejének (wall_top) alsó korlátja minden olyan évben, amikor a
        fedél látszik (lid). A lid_shown a fedelet csak akkor mutatja, ha a fal kész (walls = 1:
        a fal teteje az eresz, `top`), vagy a talp fölötti fal (span·walls) legalább
        slope_top + WALL_FIRST_M; a building_z a falat base + span·walls-ra emeli (a romfal ennél
        csak magasabb, az elhagyott ház süllyedése ugyanezen a walls-on megy át). Így látszó
        fedélnél a fal teteje ≥ base + min(top − base, slope_top + WALL_FIRST_M), a lebegőpontos
        kerekítésen belül (néhány ulp, ~1e-13 m). A földből kiemelkedő műemlék (`rise`) fedele
        végig látszik: nincs korlát (−∞); nem véges mezőnél (NaN, ±∞) szintén −∞."""
        if self.rise:
            return -math.inf
        got = self.base + min(self.top - self.base, self.slope_top + WALL_FIRST_M)
        # Codex #452 P2: nem véges bemenetnél (NaN slope_top: a min() a másik ágat adná) nincs
        # korlát, a kockánkénti modell dönt
        if not all(map(math.isfinite, (self.base, self.top, self.slope_top, got))):
            return -math.inf
        return got
