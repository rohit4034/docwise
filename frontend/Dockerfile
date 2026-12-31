FROM php:8.3-cli

# Laravel 12 requires ext-ctype, dom, fileinfo, filter, hash, mbstring,
# openssl, pcre, session, tokenizer and xml. The bare php:8.3-cli image
# lacks mbstring/xml, which made `composer install` fail to resolve
# laravel/framework; Laravel 11 is also blocked by Composer security advisories.
RUN apt-get update \
 && apt-get install -y --no-install-recommends unzip git libzip-dev libonig-dev libxml2-dev \
 && docker-php-ext-install zip mbstring bcmath xml dom simplexml \
 && curl -sS https://getcomposer.org/installer | php -- --install-dir=/usr/local/bin --filename=composer \
 && rm -rf /var/lib/apt/lists/*

# PHP defaults (upload_max_filesize=2M, post_max_size=8M) reject real
# documents before Laravel/backend limits (20MB/25MB) ever apply.
RUN printf 'upload_max_filesize=25M\npost_max_size=26M\n' \
      > "$PHP_INI_DIR/conf.d/uploads.ini"

WORKDIR /app
COPY . .
RUN composer install --no-dev --no-interaction --prefer-dist --optimize-autoloader \
 && mkdir -p storage/framework/sessions storage/framework/views storage/framework/cache/data storage/logs bootstrap/cache \
 && chmod -R 777 storage bootstrap/cache \
 && php artisan package:discover --ansi

EXPOSE 8080
CMD ["php", "artisan", "serve", "--host=0.0.0.0", "--port=8080"]
