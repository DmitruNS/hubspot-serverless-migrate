const axios = require("axios");
const { format } = require("./helpers");

exports.main = (context, sendResponse) => {
  axios
    .post(`${process.env.API_BASE}/events`, context.body, {
      headers: { Authorization: `Bearer ${process.env.EXAMPLE_API_KEY}` },
    })
    .then((r) => sendResponse({ statusCode: 200, body: format(r.data) }))
    .catch((e) => sendResponse({ statusCode: 502, body: { error: e.message } }));
};
