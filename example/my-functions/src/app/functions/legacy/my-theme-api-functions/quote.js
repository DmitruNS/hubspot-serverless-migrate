exports.main = (context, sendResponse) => {
  const name = (context.params.name || ["friend"])[0];
  if (context.limits.timeRemaining < 1000) {
    return sendResponse({ statusCode: 503, body: "busy" });
  }
  sendResponse({ statusCode: 200, body: { quote: `Hello, ${name}` }, headers: { "Cache-Control": "no-store" } });
};
