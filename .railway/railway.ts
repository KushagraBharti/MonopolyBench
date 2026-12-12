import { defineRailway, project, service, volume } from "railway/iac";

export const partial = "monopolybench";

export default defineRailway(() => {
  const region = "us-east4-eqdc4a";
  const data = volume("monopolybench-volume", { region, sizeMB: 50000 });
  const monopolybench = service("monopolybench", {
    build: { buildEnvironment: "V3", builder: "DOCKERFILE", dockerfilePath: "deploy/Dockerfile.railway" },
    start: "python -m monopoly_api.serve",
    healthcheck: "/api/health",
    healthcheckTimeout: 120,
    replicas: { [region]: 1 },
    volumeMounts: { "/data": data },
    deploy: { drainingSeconds: 180, restartPolicyType: "ON_FAILURE", restartPolicyMaxRetries: 10 },
  });

  return project("MonopolyBench", {
    variables: { managed: false },
    resources: [monopolybench, data],
  });
});
