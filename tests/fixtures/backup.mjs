// Writes polkadotjs_backup.json: an ED25519 account exported the way polkadot.js apps does.
// Run from a checkout with @polkadot/keyring: node tests/fixtures/backup.mjs
import { writeFileSync } from "node:fs";
import { Keyring } from "@polkadot/keyring";
import { cryptoWaitReady } from "@polkadot/util-crypto";
await cryptoWaitReady();
const pair = new Keyring({ type: "ed25519", ss58Format: 32 }).addFromMnemonic(
  "bottom drive obey lake curtain smoke basket hold race lonely fit walk", { name: "controller" });
writeFileSync(new URL("./polkadotjs_backup.json", import.meta.url), JSON.stringify(pair.toJson("correct horse"), null, 1) + "\n");
console.log(pair.address);
