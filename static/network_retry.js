/* Resend a request the network dropped before Rally saw it.
 *
 * A browser keeps its connection to Rally open between requests and reuses
 * it. If the server closes that connection at the moment the browser sends
 * on it, the request is lost on the wire: fetch() rejects with a TypeError
 * ("Load failed" in Safari), the server never sees the request, and the page
 * says "Failed to save item" although nothing was wrong. Safari does not
 * resend it itself, not even a PUT. The production server keeps idle
 * connections open longer than Safari does (entrypoint.sh), which closes that
 * window there; this covers other browsers and any other blip on the way.
 *
 * A request is sent a second time only when the network failed (a TypeError,
 * never an HTTP error status or an abort) and only when sending it twice
 * changes nothing: GET, HEAD, PUT, DELETE and OPTIONS. A POST is never
 * resent, because when the network fails after the server has answered, a
 * second POST would add a second task.
 *
 * Loaded by base.html on every page, before any other script, so every
 * fetch() on every page goes through it.
 */
(function () {
    const RESENDABLE = new Set(['GET', 'HEAD', 'PUT', 'DELETE', 'OPTIONS']);
    const nativeFetch = window.fetch.bind(window);

    window.fetch = async function fetchWithResend(input, init) {
        const method = String(
            (init && init.method) || (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();
        if (!RESENDABLE.has(method)) return nativeFetch(input, init);
        // A Request's body can be read once, so keep an unread copy for the resend.
        const again = input instanceof Request ? input.clone() : input;
        try {
            return await nativeFetch(input, init);
        } catch (error) {
            const aborted = init && init.signal && init.signal.aborted;
            if (!(error instanceof TypeError) || aborted) throw error;
            return nativeFetch(again, init);
        }
    };
})();
