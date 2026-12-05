# Extra Caddy sites

Files named `*.caddy` here are added to the Caddyfile. Use one when this server's Caddy should
also give HTTPS to something else, such as your own LiveKit server:

```
livekit.example.com {
	reverse_proxy 10.0.0.5:7880
}
```

Then set `LIVEKIT_PUBLIC_URL=wss://livekit.example.com` in `deploy/.env`.
