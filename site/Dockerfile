# A voltegyszeregyvaros.com és az oncetherewasacity.com statikus oldala (Coolify, build context: site/).
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html filmek.json hero.jpg favicon.svg favicon.ico apple-touch-icon.png /usr/share/nginx/html/
COPY reszletek /usr/share/nginx/html/reszletek
COPY angol.sed /tmp/angol.sed
RUN cp -r /usr/share/nginx/html /usr/share/nginx/en \
 && find /usr/share/nginx/en -name index.html -exec sed -i -f /tmp/angol.sed {} + \
 && mv /usr/share/nginx/en/reszletek /usr/share/nginx/en/details
# Hibás nginx.conf az építést buktassa el, ne az élő oldalt.
RUN nginx -t
EXPOSE 80
