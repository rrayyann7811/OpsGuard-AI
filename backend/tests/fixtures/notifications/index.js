'use strict';

const queue = [];

function formatMessage(event) {
  return {
    to: event.email,
    subject: 'Order received',
    text: 'Your order is being prepared.',
  };
}

function enqueue(event) {
  const message = formatMessage(event);
  validate(message);
  queue.push(message);
  return queue.length;
}

function validate(message) {
  const recipient = message.to;

  if (!recipient) {
    throw new Error('Missing recipient');
  }
}

module.exports = { enqueue };
