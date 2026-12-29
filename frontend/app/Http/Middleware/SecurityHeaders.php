<?php
namespace App\Http\Middleware;

use Closure;
use Illuminate\Http\Request;

class SecurityHeaders
{
    public function handle(Request $request, Closure $next)
    {
        $response = $next($request);
        $response->headers->set('X-Content-Type-Options', 'nosniff');
        $response->headers->set('X-Frame-Options', 'DENY');
        $response->headers->set('Referrer-Policy', 'no-referrer');
        $response->headers->set('Permissions-Policy',
            'camera=(), microphone=(), geolocation=()');
        // Inline styles/scripts exist in Blade views; everything else
        // is same-origin only, which blocks external exfiltration and
        // framing. Tighten script-src when inline JS is extracted.
        $response->headers->set('Content-Security-Policy',
            "default-src 'self'; script-src 'self' 'unsafe-inline'; ".
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; ".
            "connect-src 'self'; frame-ancestors 'none'; ".
            "base-uri 'self'; form-action 'self'");
        if ($request->secure()) {
            $response->headers->set('Strict-Transport-Security',
                'max-age=31536000; includeSubDomains');
        }
        return $response;
    }
}
