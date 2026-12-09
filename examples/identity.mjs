import { randomBytes } from 'node:crypto';
import { digest } from '../src/contracts.mjs';

// Run locally once. The bearer token goes to the client, its digest to the server.
const token = randomBytes(32).toString('hex');
const principals = { [digest(token)]: { user: 'demo-admin', departments: ['academic'], admin: true } };
console.log('Bearer token: ' + token);
console.log('PRINCIPALS_JSON=' + JSON.stringify(principals));
