<?php
use Illuminate\Foundation\Application;
use Illuminate\Foundation\Configuration\Exceptions;
use Illuminate\Foundation\Configuration\Middleware;
use App\Http\Middleware\SecurityHeaders;
return Application::configure(basePath: dirname(__DIR__))
    ->withRouting(web: __DIR__.'/../routes/web.php')
    ->withMiddleware(function (Middleware $middleware) {
        // Behind Dokploy/Traefik: trust private-network proxies so
        // $request->ip() is the real visitor IP. Without this every
        // visitor shares the Traefik container IP and the API's
        // per-IP auth rate limits become global (signup/resend
        // exhaust for everyone after 10 attempts/hour).
        $middleware->trustProxies(at: [
            '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
        ]);
        // All forms carry @csrf; no CSRF exceptions.
        $middleware->append(SecurityHeaders::class);
    })
    ->withExceptions(function (Exceptions $exceptions) {})
    ->create();
