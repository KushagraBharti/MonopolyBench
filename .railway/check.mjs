import assert from "node:assert/strict";
import configuration, { partial } from "./railway.ts";

// Check the SDK's resolved service, including the mount omitted by the legacy importer.
const { resources, variables } = configuration();
const app = resources.find(resource => resource.address === "service.monopolybench");
const data = resources.find(resource => resource.address === "volume.monopolybench-volume");
assert.equal(partial, "monopolybench");
assert.equal(variables.managed, false);
assert.equal(app.build.builder, "DOCKERFILE");
assert.equal(app.build.dockerfilePath, "deploy/Dockerfile.railway");
assert.equal(app.deploy.startCommand, "python -m monopoly_api.serve");
assert.equal(app.deploy.healthcheckPath, "/api/health");
assert.equal(app.deploy.healthcheckTimeout, 120);
assert.equal(app.deploy.drainingSeconds, 180);
assert.equal(app.deploy.restartPolicyType, "ON_FAILURE");
assert.equal(app.deploy.restartPolicyMaxRetries, 10);
assert.deepEqual(app.deploy.multiRegionConfig, { [data.config.region]: { numReplicas: 1 } });
const mount = app.volumeAttachments?.[data.name];
assert.ok(mount, "Missing persistent Railway volume for /data");
assert.equal(mount.volume, data.address);
assert.equal(mount.mountPath, "/data");
