# Az oncetherewasacity.com lapjai a magyar lapokból (Dockerfile): fejléc, márkanév, csatornák, cím.
s|<html lang="hu">|<html lang="en">|
s|<title>Részletek: \(.*\) – Volt egyszer egy város</title>|<title>Details: \1 – Once There Was a City</title>|
s|content="Részletek: \(.*\) – Volt egyszer egy város"|content="Details: \1 – Once There Was a City"|
s|content="\(.*\) története 3D timelapse filmen: [^"]*"|content="The history of \1 in a 3D timelapse film: where to watch it, and the maps, photographs and texts behind it."|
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
s|https://voltegyszeregyvaros\.substack\.com"|https://oncetherewasacity.substack.com"|
/facebook\.com\/groups\//d
# A filmek részletei az angol oldalon /details/ alatt vannak (Dockerfile, nginx.conf).
s|oncetherewasacity\.com/reszletek/|oncetherewasacity.com/details/|g
s|href: f\.reszletek }|href: f.reszletek.replace("reszletek/", "details/") }|
