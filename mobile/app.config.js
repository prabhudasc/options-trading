const withCleartextTraffic = require("./plugins/withCleartextTraffic");

module.exports = ({ config }) => {
  const baseConfig = {
    ...config,
    android: {
      ...config.android,
      googleServicesFile: process.env.GOOGLE_SERVICES_JSON || "./google-services.json",
    },
  };
  if (process.env.EAS_BUILD_PROFILE === "production") {
    return baseConfig;
  }
  return withCleartextTraffic(baseConfig);
};
