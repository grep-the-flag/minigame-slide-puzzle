FROM python:3.15-alpine@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd

# The digest says what the build starts from; the upgrade takes the fixes that exist since.
RUN apk upgrade --no-cache

# No installer: the game installs nothing at run time, and `pip` carries libraries of its own that
# would have to be kept free of findings. `ensurepip` holds a second copy of it.
RUN rm -rf /usr/local/bin/pip* /usr/local/lib/python3.15/site-packages/pip* \
      /usr/local/lib/python3.15/ensurepip

# The user the server becomes once it has read what root alone may read. It owns the game's state and
# can write nowhere else; `/dev/shm` and `/dev/mqueue` are mounts, which the server closes when it
# starts. No setuid or setgid program.
RUN addgroup -S -g 990 game \
 && adduser -S -D -H -h / -s /sbin/nologin -u 990 -G game game \
 && install -d -o game -g game -m 0700 /var/lib/game \
 && chmod 0755 /tmp /var/tmp \
 && find / -xdev -type f \( -perm -4000 -o -perm -2000 \) -exec chmod ug-s {} +

COPY --chmod=0644 image/__main__.py /opt/game/
COPY --chmod=0644 game/ /opt/game/game/
COPY --chmod=0644 web/ /opt/game/web/
RUN chmod 0755 /opt/game /opt/game/game /opt/game/web && python3 -m compileall -q /opt/game

EXPOSE 8000
# It starts as root, and ends with the server: nothing inside starts it again.
CMD ["/usr/local/bin/python3", "-I", "/opt/game"]
