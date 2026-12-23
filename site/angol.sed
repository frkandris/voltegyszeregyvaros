# Az oncetherewasacity.com lapjai a magyar lapokból (Dockerfile): fejléc, márkanév, csatornák, cím.
s|<html lang="hu">|<html lang="en">|
s|<title>Források: \(.*\) – Volt egyszer egy város</title>|<title>Sources: \1 – Once There Was a City</title>|
s|content="Források: \(.*\) – Volt egyszer egy város"|content="Sources: \1 – Once There Was a City"|
s|content="Milyen térképek, fényképek és szövegek alapján készült a \(.*\) történetét bemutató 3D timelapse film\."|content="The maps, photographs and texts behind the 3D timelapse film about \1."|
s|<title>Volt egyszer egy város – [^<]*</title>|<title>Once There Was a City – 3D timelapse films of how cities grew</title>|
s|\(og:title" content="\)Volt egyszer egy város – [^"]*"|\1Once There Was a City – 3D timelapse films of how cities grew"|
s|content="3D timelapse filmek városokról: [^"]*"|content="3D timelapse films: watch cities and towns grow, from the first houses to today, built from old maps, photographs and local history."|
s|\(property="og:[a-z]*" content="https://\)voltegyszeregyvaros\.com|\1oncetherewasacity.com|
s|\(class="brand" href="[^"]*">\)Volt egyszer egy város|\1Once There Was a City|
s|<h1>Volt egyszer egy város</h1>|<h1>Once There Was a City</h1>|
s|\(class="name">\)Volt egyszer egy város|\1Once There Was a City|
s|<li><a href="mailto:andris@voltegyszeregyvaros\.com">andris@voltegyszeregyvaros\.com|<li><a href="mailto:andris@oncetherewasacity.com">andris@oncetherewasacity.com|
s|youtube\.com/@voltegyszeregyvaros|youtube.com/@oncetherewasacity|
s|tiktok\.com/@voltegyszeregyvar"|tiktok.com/@oncetherewasacity"|
s|instagram\.com/voltegyszeregyvaros|instagram.com/oncetherewasacity|
s|facebook\.com/voltegyszeregyvaros|facebook.com/oncetherewasacity|
s|https://voltegyszeregyvaros\.substack\.com|https://oncetherewasacity.substack.com|
/facebook\.com\/groups\//d
# Az angol oldalon a forrásoldalak útja /sources/ (a régi /forrasok/ linkek átirányítással élnek, nginx.conf).
s|oncetherewasacity\.com/forrasok/|oncetherewasacity.com/sources/|g
s|href: f\.forrasok }|href: f.forrasok.replace("forrasok/", "sources/") }|
