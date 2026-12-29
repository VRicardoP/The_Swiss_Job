// @vitest-environment node
import { readFileSync } from 'node:fs'
import { expect, it } from 'vitest'

const root = new URL('../../', import.meta.url)

it('resolves the backend host from the image default, never hardcoded', () => {
  const nginx = readFileSync(new URL('nginx.conf', root), 'utf8')
  const dockerfile = readFileSync(new URL('Dockerfile.prod', root), 'utf8')
  expect(nginx).toContain('proxy_pass http://${SWISSJOB_BACKEND_HOST}:8000;')
  expect(dockerfile).toContain('ENV SWISSJOB_BACKEND_HOST=swissjob-backend')
  expect(dockerfile).toContain('COPY nginx.conf /etc/nginx/templates/default.conf.template')
})
