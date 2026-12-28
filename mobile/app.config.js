const withCleartextTraffic = require("./plugins/withCleartextTraffic");

module.exports = ({ config }) =>
  withCleartextTraffic({
    ...config,
    android: {
      ...config.android,
      googleServicesFile: process.env.GOOGLE_SERVICES_JSON || "./google-services.json",
    },
  });
