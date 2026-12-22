# postgres:18.7-trixie as Docker Hub publishes it for the PostgreSQL security release of 2026-11-12: the
# digest of its multi-arch index (docker-library/postgres 185fae3, 18/trixie), whose linux/amd64 image
# (sha256:c7fedce47eff6a78cb35dad6b627f0d684107f75ab15c0870e40c093766ba452, config
# sha256:3cccc725163a95947178f4da5e9bf16add75cb286170ac5a2cd2f6513534955d) carries postgresql-18
# 18.7-1.pgdg13+2 on libc6 2.41-12+deb13u4. With a digest the tag is only a label, so every build,
# --pull included, starts from this base until the digest here changes
FROM postgres:18.7-trixie@sha256:2ea8630df176ad090ec92136dee850397c5af8781e4bcf2e4162593691c61bbc
LABEL maintainer="jaaql.io"

ARG POSTGRES_VERSION="18"
# Old volumes hold clusters of this version; its binaries are kept in the image so the
# entrypoint can pg_upgrade them in place
ARG OLD_POSTGRES_VERSION="16"
# The first PGDG builds that carry the fixes of the 2026-11-12 security release (CVE-2026-6460 and 51
# more). CVE-2026-6460's composite-type versioning protects only C code compiled against the new
# headers, so the PGDG plpgsql_check must be its rebuild against them (2.10.16-1.pgdg13+2, which
# depends on postgresql-18 >> 18.7) and the jaaql extension, compiled below, needs the dev headers
# of exactly the server the image runs; the build fails on anything older
ARG POSTGRES_MIN_PACKAGE="18.7-1.pgdg13+2"
ARG OLD_POSTGRES_MIN_PACKAGE="16.16-1.pgdg13+1"
ARG PLPGSQL_CHECK_MIN_PACKAGE="2.10.16-1.pgdg13+2"

# The postgres 18 image moved its default data directory to /var/lib/postgresql/18/docker;
# pin the pre-18 path so existing volume mounts keep working
ENV PGDATA /var/lib/postgresql/data

EXPOSE 80
EXPOSE 443

ENV PY_PATH /usr/local/bin/python3
ENV PIP_PATH /usr/local/bin/pip3
ENV GUNICORN_PATH /usr/local/bin/gunicorn
ENV CERTBOT_PATH /usr/local/bin/certbot
ENV INSTALL_PATH /JAAQL-middleware-python
ENV JAAQL_CONFIG_LOC /JAAQL-config
ENV JAAQL_DEPLOYED true
ENV PIGGYBACK_LETSENCRYPT FALSE
ENV JAAQL_CONVERT_DATES true

ENV LANG en_GB.UTF-8
ENV LANGUAGE en_GB:en
ENV LC_ALL en_GB.UTF-8

ARG CHROME_VERSION="156.0.8078.47"
ARG CHROME_SHA256="e6c94490f0b6b337225aeb2d2a5034858516b7017356980ba94f5176d8774a50"
ARG CHROMEDRIVER_SHA256="2a5024610c53f340a1aaa5d9a3e2a4fa448be7d71cca5238bd8c3c7f16181df4"
ARG PYTHON_MAJOR_VERSION="3.14"
ARG PYTHON_VERSION="${PYTHON_MAJOR_VERSION}.9"
ARG PYTHON_SHA256="e02d9ac21cebda6e46435369744a92c65cc7cd8669697694122cf97ffacd1e53"
ARG NGINX_VERSION="1.31.11"
# nginx.org's nginx and the Python below take their TLS from the base's libssl3t64. 3.5.10-1~deb13u1 is
# trixie-security's build of OpenSSL 3.5.10 (2026-12-01); the base above was cut before it, so the upgrade
# below must bring it in, and the build fails on anything older
ARG OPENSSL_MIN_PACKAGE="3.5.10-1~deb13u1"
# The primary keys nginx.org's nginx_signing.key must hold, by fingerprint. nginx.org's install guide
# for Debian (https://nginx.org/en/linux_packages.html) publishes 573BFD6B...BF62 ("nginx signing key",
# rsa2048 of 2011, expires 2027-05-24) and says the file can hold other keys that sign the packages: the
# rsa4096 keys of 2024-05-29 signing-key-2 (8540A6F1...6B46, which signs the trixie mainline repository)
# and signing-key-3 (9E9BE90E...A2B3), each certified by 573BFD6B...BF62. nginx's official Docker image
# (github.com/nginx/docker-nginx) trusts these same three
ARG NGINX_SIGNING_FINGERPRINTS="573BFD6B3D8FBC641079A6ABABF5BD827BD9BF62 8540A6F18833A80E9C1653A42FD21310B49F6B46 9E9BE90EACBCDE69FE9B204CBCDCD8A38D88A2B3"
ARG NODE_VERSION="24.22.1"
ARG NODE_SHA256="6c172a9ab6718f7b801fb5a7bd486af2ee5e32758086a04b84fcce2aa77095e6"

VOLUME /etc/letsencrypt
VOLUME $INSTALL_PATH/vault
COPY docker/jaaql.service /lib/systemd/system/jaaql.service
VOLUME /etc/nginx/sites-available/
COPY ./pgextension /pgextension
COPY ./plpgsql_check /plpgsql_check

COPY docker/75-emoji.conf /etc/fonts/conf.d/75-emoji.conf

# Chrome for Testing ships its own root store and, headless, neither fetches CRLSets nor enforces
# certificate transparency, so it still trusted the eMudhra root and TLS intermediates whose private
# keys became public in October 2026. It reads managed policies from this directory only
COPY docker/chrome-policies/distrust-emudhra.json /etc/opt/chrome_for_testing/policies/managed/distrust-emudhra.json

RUN apt-get update && apt-get -y upgrade && \
    apt-get install -y build-essential && \
    apt install -y libpq-dev && \
    apt-get install -y --no-install-recommends cron && \
    mkdir -p /etc/letsencrypt/live && \
    apt-get install -y --no-install-recommends \
        curl gnupg2 ca-certificates lsb-release && \

    ## import nginx.org's signing keys only if nginx_signing.key holds exactly the primary keys
    ## NGINX_SIGNING_FINGERPRINTS names, and fail the build on any other set
    curl -fsSL -o /tmp/nginx_signing.key https://nginx.org/keys/nginx_signing.key && \
    mkdir -m 700 /tmp/nginx-gnupg && \
    NGINX_KEYS="$(gpg --homedir /tmp/nginx-gnupg --batch --show-keys --with-colons /tmp/nginx_signing.key \
      | awk -F: '$1 == "pub" { primary = 1; next } $1 == "fpr" && primary { print $10; primary = 0 }' | sort | xargs)" && \
    if [ "$NGINX_KEYS" != "$(printf '%s\n' $NGINX_SIGNING_FINGERPRINTS | sort | xargs)" ]; then \
      echo "nginx_signing.key holds the keys '$NGINX_KEYS', expected exactly $NGINX_SIGNING_FINGERPRINTS" >&2; exit 1; fi && \
    gpg --homedir /tmp/nginx-gnupg --batch --dearmor -o /usr/share/keyrings/nginx-archive-keyring.gpg /tmp/nginx_signing.key && \
    rm -rf /tmp/nginx_signing.key /tmp/nginx-gnupg && \

    ## add the nginx.org *mainline* repo for this Debian release
    echo "deb [signed-by=/usr/share/keyrings/nginx-archive-keyring.gpg] \
      http://nginx.org/packages/mainline/debian $(lsb_release -cs) nginx" \
      > /etc/apt/sources.list.d/nginx.list && \

    ## pin nginx.org above Debian’s copy so upgrades stay on the newer track
    printf 'Package: *\nPin: origin nginx.org\nPin-Priority: 900\n' \
      > /etc/apt/preferences.d/99nginx && \

    ## refresh metadata
    apt-get update && \

    ## fonts-urw-base35 (Nimbus, URW Bookman, URW Gothic, C059, P052, Z003 and fontconfig's aliases to them)
    ## used to come with ImageMagick's ghostscript
    apt-get install -y --no-install-recommends \
        fontconfig \
        fonts-dejavu-core \
        fonts-liberation \
        fonts-noto-core \
        fonts-noto-cjk \
        fonts-noto-color-emoji \
        fonts-urw-base35 && \

    mkdir -p /etc/fonts/conf.d && \
    fc-cache -f && \

    ## install exactly NGINX_VERSION for this Debian release, fail the build if apt resolved anything
    ## else or the build lacks HTTP/3, and show the full build (OpenSSL, modules) in the build log
    apt-get install -y --no-install-recommends nginx=${NGINX_VERSION}-1~$(lsb_release -cs) && \
    nginx -v 2>&1 | grep -qx "nginx version: nginx/${NGINX_VERSION}" && \
    nginx -V 2>&1 | grep -q -- "--with-http_v3_module" && \
    nginx -V && \
    LIBSSL_PKG="$(dpkg-query -W -f='${Version}' libssl3t64)" && \
    echo "libssl3t64 $LIBSSL_PKG" && \
    if ! dpkg --compare-versions "$LIBSSL_PKG" ge "${OPENSSL_MIN_PACKAGE}"; then \
      echo "expected libssl3t64 >= ${OPENSSL_MIN_PACKAGE}" >&2; exit 1; fi && \

    ## clang 19 + llvm tooling (PGO/LTO) for the CPython build, from Debian main; purged after use.
    ## libclang-rt-19-dev supplies libclang_rt.profile.a, required by PGO instrumentation
    apt-get install -y --no-install-recommends clang-19 llvm-19 libclang-rt-19-dev && \
    ln -s /usr/bin/llvm-profdata-19 /usr/local/bin/llvm-profdata && \
    ln -s /usr/bin/llvm-ar-19 /usr/local/bin/llvm-ar && \
    ln -s /usr/bin/llvm-ranlib-19 /usr/local/bin/llvm-ranlib && \
    ln -s /usr/bin/llvm-nm-19 /usr/local/bin/llvm-nm && \

    ## old postgres binaries so the entrypoint can pg_upgrade old data volumes, new dev headers
    ## to build the jaaql extension, and plpgsql_check for the new major from PGDG
    mkdir -p /etc/postgresql-common/createcluster.d && \
    echo "create_main_cluster = false" > /etc/postgresql-common/createcluster.d/jaaql-no-main.conf && \
    apt-get install -y --no-install-recommends postgresql-${OLD_POSTGRES_VERSION} \
      postgresql-server-dev-${POSTGRES_VERSION} postgresql-${POSTGRES_VERSION}-plpgsql-check && \
    ## fail unless the server, plpgsql_check and the old cluster's binaries are at least the builds of the
    ## 2026-11-12 security release and the dev headers the jaaql extension is compiled with are exactly
    ## the server's, and show what was installed in the build log
    PG_PKG="$(dpkg-query -W -f='${Version}' postgresql-${POSTGRES_VERSION})" && \
    PG_DEV_PKG="$(dpkg-query -W -f='${Version}' postgresql-server-dev-${POSTGRES_VERSION})" && \
    PLPGSQL_CHECK_PKG="$(dpkg-query -W -f='${Version}' postgresql-${POSTGRES_VERSION}-plpgsql-check)" && \
    OLD_PG_PKG="$(dpkg-query -W -f='${Version}' postgresql-${OLD_POSTGRES_VERSION})" && \
    echo "postgresql-${POSTGRES_VERSION} $PG_PKG, postgresql-server-dev-${POSTGRES_VERSION} $PG_DEV_PKG, postgresql-${POSTGRES_VERSION}-plpgsql-check $PLPGSQL_CHECK_PKG, postgresql-${OLD_POSTGRES_VERSION} $OLD_PG_PKG" && \
    if ! dpkg --compare-versions "$PG_PKG" ge "${POSTGRES_MIN_PACKAGE}" || [ "$PG_DEV_PKG" != "$PG_PKG" ] || \
       ! dpkg --compare-versions "$PLPGSQL_CHECK_PKG" ge "${PLPGSQL_CHECK_MIN_PACKAGE}" || \
       ! dpkg --compare-versions "$OLD_PG_PKG" ge "${OLD_POSTGRES_MIN_PACKAGE}"; then \
      echo "expected postgresql-${POSTGRES_VERSION} >= ${POSTGRES_MIN_PACKAGE} with dev headers of the same version, postgresql-${POSTGRES_VERSION}-plpgsql-check >= ${PLPGSQL_CHECK_MIN_PACKAGE} and postgresql-${OLD_POSTGRES_VERSION} >= ${OLD_POSTGRES_MIN_PACKAGE}" >&2; exit 1; fi && \

    apt-get -y install libbz2-dev && \
    apt-get install dos2unix && \
    apt -y install bzip2 && \
    apt -y install wget && \
    wget https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tar.xz && \
    echo "${PYTHON_SHA256}  Python-${PYTHON_VERSION}.tar.xz" | sha256sum -c - && \
    tar xf Python-${PYTHON_VERSION}.tar.xz && \
    rm -rf Python-${PYTHON_VERSION}.tar.xz && \
    apt install build-essential zlib1g-dev -y \
    libncurses-dev libgdbm-dev libnss3-dev -y \
    libssl-dev libreadline-dev libffi-dev libbz2-dev curl -y && \
    cd /Python-${PYTHON_VERSION} && \
    CC=clang-19 CXX=clang++-19 ./configure --enable-optimizations --with-lto --with-tail-call-interp --disable-test-modules --without-doc-strings --prefix=/usr/local --with-ensurepip=install && \
    make install && \
    cd ../ && \
    rm -rf /Python-${PYTHON_VERSION} && \
    $PY_PATH -m ensurepip --default-pip && \
    $PY_PATH -mpip install -U pip wheel && \
    $PY_PATH -mpip install certbot==5.12.1 certbot-nginx==5.12.1 acme==5.12.1 cryptography==50.0.2 pyOpenSSL==26.4.0 && \
    apt-get install unzip && \
    wget --no-verbose -O /tmp/chrome.zip https://storage.googleapis.com/chrome-for-testing-public/${CHROME_VERSION}/linux64/chrome-linux64.zip && \
    echo "${CHROME_SHA256}  /tmp/chrome.zip" | sha256sum -c - && \
    unzip /tmp/chrome.zip -d /opt/ && \
    ln -s /opt/chrome-linux64/chrome /usr/bin/google-chrome && \
    rm /tmp/chrome.zip && \
    wget -N https://storage.googleapis.com/chrome-for-testing-public/${CHROME_VERSION}/linux64/chromedriver-linux64.zip -P ~/ && \
    echo "${CHROMEDRIVER_SHA256}  $HOME/chromedriver-linux64.zip" | sha256sum -c - && \
    unzip ~/chromedriver-linux64.zip -d ~/ && \
    rm ~/chromedriver-linux64.zip && \
    mv -f ~/chromedriver-linux64/chromedriver /usr/local/bin/chromedriver && \
    rm -rf ~/chromedriver-linux64 && \
    chown root:root /usr/local/bin/chromedriver && \
    chmod 0755 /usr/local/bin/chromedriver && \
    ## the libraries Chrome for Testing loads (its deb.deps), libasound2t64 and libvulkan1 included, which
    ## gstreamer1.0-libav and xorg used to bring in. The email service runs Chrome --headless=new, which
    ## needs no X server, so there is no xorg, Xvfb or X core fonts, nor FFmpeg or ImageMagick
    apt-get install -y libnss3-tools libatk-bridge2.0-0t64 libcups2-dev libxkbcommon-x11-0 libxcomposite-dev libxrandr2 libgbm-dev libgtk-3-0t64 libasound2t64 libvulkan1 && \
    /bin/mkdir -p '/usr/share/postgresql/'${OLD_POSTGRES_VERSION}'/extension' && \
    /bin/mkdir -p '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib' && \
    /usr/bin/install -c -m 644 /pgextension/jaaql.control '/usr/share/postgresql/'${OLD_POSTGRES_VERSION}'/extension/' && \
    /usr/bin/install -c -m 644 /pgextension/jaaql--1.0.0.sql  '/usr/share/postgresql/'${OLD_POSTGRES_VERSION}'/extension/' && \
    /usr/bin/install -c -m 755 /pgextension/bin/jaaql.so '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/' && \
    /bin/mkdir -p '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode/jaaql' && \
    /bin/mkdir -p '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/jaaql/ && \
    /usr/bin/install -c -m 644 /pgextension/bin/jaaql.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/jaaql/./ && \
    mv /pgextension/bin/jaaql.index.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode' && \
    cd /plpgsql_check && \
    /usr/bin/install -c -m 755  plpgsql_check.so '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/plpgsql_check.so' && \
    /usr/bin/install -c -m 644 .//plpgsql_check.control '/usr/share/postgresql/'${OLD_POSTGRES_VERSION}'/extension/' && \
    /usr/bin/install -c -m 644 .//plpgsql_check--2.5.sql  '/usr/share/postgresql/'${OLD_POSTGRES_VERSION}'/extension/' && \
    /bin/mkdir -p '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode/plpgsql_check' && \
    /bin/mkdir -p '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/assign.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/catalog.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/check_expr.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/check_function.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/expr_walk.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/format.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/parser.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/pldbgapi2.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/plpgsql_check.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/pragma.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/profiler.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/report.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/stmtwalk.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/tablefunc.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/tracer.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 src/typdesc.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode'/plpgsql_check/src/ && \
    /usr/bin/install -c -m 644 plpgsql_check.index.bc '/usr/lib/postgresql/'${OLD_POSTGRES_VERSION}'/lib/bitcode' && \
    cd ../ && \
    ## build the jaaql extension from source against the new postgres major (the vendored .so
    ## above is a postgres 16 binary and only loads into the old cluster during pg_upgrade)
    cd /pgextension && \
    make PG_CONFIG=/usr/lib/postgresql/${POSTGRES_VERSION}/bin/pg_config with_llvm=no && \
    make PG_CONFIG=/usr/lib/postgresql/${POSTGRES_VERSION}/bin/pg_config with_llvm=no install && \
    ## pg_upgrade's binary-mode dump recreates extensions at their old version, so the 2.5
    ## install script must exist alongside the newer PGDG plpgsql_check
    /usr/bin/install -c -m 644 /plpgsql_check/plpgsql_check--2.5.sql '/usr/share/postgresql/'${POSTGRES_VERSION}'/extension/' && \
    cd / && \
    rm -rf /usr/local/lib/python${PYTHON_MAJOR_VERSION}/test && \
    rm -rf /Python-${PYTHON_VERSION} && \
    rm -rf /Python-${PYTHON_VERSION}.tar.xz && \
    apt-get -y install locales && \
    sed -i '/en_GB.UTF-8/s/^# //g' /etc/locale.gen && \
    locale-gen && \
    curl -fsSLo /tmp/node.tar.xz https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz && \
    echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c - && \
    tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 && \
    rm /tmp/node.tar.xz

COPY requirements.txt $INSTALL_PATH/requirements.txt

RUN sed -i 's/\[binary\]/[c]/g' $INSTALL_PATH/requirements.txt && \
    $PY_PATH -mpip install -r $INSTALL_PATH/requirements.txt && \
    apt-get purge -y --auto-remove build-essential zlib1g-dev libncurses-dev libgdbm-dev libnss3-dev libssl-dev libreadline-dev libffi-dev libbz2-dev unzip bzip2 wget clang-19 llvm-19 libclang-rt-19-dev postgresql-server-dev-${POSTGRES_VERSION} && \
    rm -f /usr/local/bin/llvm-profdata /usr/local/bin/llvm-ar /usr/local/bin/llvm-ranlib /usr/local/bin/llvm-nm && \
    apt-get autoremove --purge -y && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /var/tmp/* /tmp/* && \
    ## fail the build while any trust store in the image still accepts a root the compromised eMudhra
    ## intermediates chain to: "emSign ECC Root CA - G3" (SHA-256 86A1ECBA...6BBE6B), or "AAA Certificate
    ## Services" (Comodo AAA Services root, SHA-256 D7A7A0FB...699EF4), the Sectigo root that cross-signed
    ## the same keys, which ca-certificates 20250419+deb13u1 blocklists too. The stores: the system bundle
    ## and /etc/ssl/certs beside it, the CApath that OpenSSL and Python's ssl also look in, by file name and
    ## by hash link (OpenSSL, curl, libpq, Python's ssl); certifi (requests, certbot); pip's own copy of
    ## certifi; and Node's bundled roots (BATON cloud procedures). EMSIGN_G3 and COMODO_AAA are the first
    ## base64 lines of their PEMs; ISRG_X1 is that of ISRG Root X1, which must be found, so a store that
    ## could not be read cannot pass for a clean one. grep -R answers 1 only when it read every file there
    ## and none matched
    EMSIGN_G3=MIICTjCCAdOgAwIBAgIKPPYHqWhwDtqLhDAKBggqhkjOPQQDAzBrMQswCQYDVQQG && \
    COMODO_AAA=MIIEMjCCAxqgAwIBAgIBATANBgkqhkiG9w0BAQUFADB7MQswCQYDVQQGEwJHQjEb && \
    ISRG_X1=MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAw && \
    dpkg --compare-versions "$(dpkg-query -W -f='${Version}' ca-certificates)" ge 20250419+deb13u1 && \
    grep -q "$ISRG_X1" /etc/ssl/certs/ca-certificates.crt && \
    grep -q "$ISRG_X1" /etc/ssl/certs/ISRG_Root_X1.pem && \
    { grep -Rqs -e "$EMSIGN_G3" -e "$COMODO_AAA" /etc/ssl/certs/; [ $? -eq 1 ]; } && \
    [ -z "$(find /etc/ssl/certs/ -iname 'emSign_ECC_Root_CA_-_G3*' -o -iname 'Comodo_AAA*')" ] && \
    $PY_PATH -I -c "import certifi, pip._vendor.certifi, sys; pems = [open(where()).read() for where in (certifi.where, pip._vendor.certifi.where)]; sys.exit(0 if all('$ISRG_X1' in pem and '$EMSIGN_G3' not in pem and '$COMODO_AAA' not in pem for pem in pems) else 1)" && \
    node -e "const roots = require('tls').rootCertificates; process.exit(roots.some(c => c.includes('$ISRG_X1')) && !roots.some(c => c.includes('$EMSIGN_G3') || c.includes('$COMODO_AAA')) ? 0 : 1)" && \
    grep -q "$EMSIGN_G3" /etc/opt/chrome_for_testing/policies/managed/distrust-emudhra.json

COPY . $INSTALL_PATH

# The user the email service's chromedriver and Chrome run as (jaaql/email/email_manager_service.py, USER__chrome)
RUN useradd --system --user-group --create-home --home-dir /var/lib/jaaql-chrome --shell /usr/sbin/nologin jaaql-chrome

RUN rm -rf $INSTALL_PATH/jaaql/config/config.ini && \
    mv $INSTALL_PATH/jaaql/config/config-docker.ini $INSTALL_PATH/jaaql/config/config.ini && \
    mkdir -p $INSTALL_PATH/www && \
    mkdir -p $INSTALL_PATH/log && \
    chown -R "$USER":www-data $INSTALL_PATH/www && \
    mv $INSTALL_PATH/docker/jaaql.sql /docker-entrypoint-initdb.d/01-jaaql.sql && \
    mv $INSTALL_PATH/docker/entrypoint.sh entrypoint.sh && \
    mv $INSTALL_PATH/docker/certbot-dns-cleanup-hook.sh certbot-dns-cleanup-hook.sh && \
    chmod +x certbot-dns-cleanup-hook.sh && \
    mv $INSTALL_PATH/docker/certbot-dns-auth-hook.sh certbot-dns-auth-hook.sh && \
    chmod +x certbot-dns-auth-hook.sh && \
    dos2unix entrypoint.sh && \
    mv $INSTALL_PATH/docker/reboot.sh reboot.sh && \
    dos2unix reboot.sh && \
    chmod +x reboot.sh && \
    mv $INSTALL_PATH/docker/recover.sh recover.sh && \
    dos2unix recover.sh && \
    mv $INSTALL_PATH/docker/pg_reboot.sh pg_reboot.sh && \
    dos2unix pg_reboot.sh && \
    mv $INSTALL_PATH/docker/pg_dev_settings.sh pg_dev_settings.sh && \
    dos2unix pg_dev_settings.sh && \
    dos2unix $INSTALL_PATH/base_reboot.sh && \
    dos2unix $INSTALL_PATH/docker/nginx_access_log.sh && \
    dos2unix $INSTALL_PATH/docker/nginx_peer.sh && \
    dos2unix $INSTALL_PATH/docker/nginx_site.sh && \
    mv $INSTALL_PATH/docker/identity-mode.sh /usr/local/bin/identity-mode && \
    dos2unix /usr/local/bin/identity-mode && \
    chmod 755 /usr/local/bin/identity-mode && \
    cd $INSTALL_PATH && \
    $PIP_PATH install -U setuptools wheel && \
    $PY_PATH setup.py sdist bdist_wheel && \
    VERSION=$(grep '^VERSION = ' /JAAQL-middleware-python/jaaql/constants.py | cut -d'=' -f2 | cut -d'"' -f2) && $PIP_PATH install --no-deps /JAAQL-middleware-python/dist/jaaql_middleware_python-"$VERSION"-py3-none-any.whl && \
    cd / && \
    mkdir -p $INSTALL_PATH/log

STOPSIGNAL SIGTERM

ENTRYPOINT ["sh", "entrypoint.sh"]
