# Shop Logging Standard

The web shop writes two logs: nginx's access log, one JSON line a request, and the database's statement log. Operations joins them to find out why a page was slow or failed. This standard says what each log must carry so the join works.

## Access Log Format

nginx writes one JSON object a line, with the time, the client's address, the method, the path, the query string, the HTTP status, the seconds it took to answer, the bytes sent and the user agent. A new field goes at the end of the object. The log rotates daily and is kept for 30 days.

## Request Ids

nginx gives every request an id and passes it to the shop in a header. The shop opens one database connection a request and names it by that id. It also puts the id in a SQLCommenter comment on every statement it sends. A statement without the id cannot be joined to its request, and a code review rejects the change that drops it.

## Customers

A customer is a person with an account at the shop. The shop shows a customer's name as a first name and a last initial, such as Ada B., and the access log records the signed-in customer's id from the shop's cookie.

The logs carry the customer's id and nothing else about them. A customer's email address is personal data and is never written to a log line, an error message or a statement comment.

## Server Errors

A server error is a request the shop answered with a status of 500 or above. Operations is paged when more than 2 percent of the requests in five minutes are server errors. Each one is traced to its request id, and from there to the database errors logged for it.

## Page Latency

Page latency is how long a visitor waits for a page: the seconds nginx took to answer, which the access log records. A page whose average latency passes 800 milliseconds for an hour is a slow page, and its owner looks at the statements the page ran.
