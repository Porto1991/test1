import pandas as pd
import numpy as np
import random
from datetime import datetime, timedelta

# Set a random seed for reproducibility
random.seed(42)

# Parameters
n = 10000  # Number of rows

# Generate proper formatted transaction IDs
transaction_ids = [f'TXN{str(i).zfill(6)}' for i in range(1, n+1)]

# Generate random timestamps within a certain range
start_date = datetime(2023, 1, 1)
timestamps = [start_date + timedelta(hours=i) for i in range(n)]

# Generate sender and receiver account IDs
account_ids = [f'ACC{str(i).zfill(5)}' for i in range(1, 101)]  # 100 unique accounts
senders = random.choices(account_ids, k=n)
receivers = random.choices(account_ids, k=n)

# Generate random transaction amounts between $10 and $50,000
amounts = [random.uniform(10, 50000) for _ in range(n)]

# Countries involved in the transaction
countries = random.choices(['US', 'GB', 'IN', 'CN', 'RU', 'BR', 'JP', 'DE', 'FR'], k=n)

# Transaction types: deposit, withdrawal, or transfer
transaction_types = random.choices(['deposit', 'withdrawal', 'transfer'], k=n)

# Transaction status: completed, pending, or failed
transaction_status = random.choices(['completed', 'pending', 'failed'], k=n)

# Currency types
currencies = random.choices(['USD', 'GBP', 'EUR', 'INR', 'CNY', 'RUB', 'BRL'], k=n)

# Fraud flag: 0 for normal, 1 for suspected fraudulent transactions
fraud_flag = random.choices([0, 1], k=n)

# Generate random transaction fees as a percentage of the amount (between 0.5% and 2%)
transaction_fees = [round(amount * random.uniform(0.005, 0.02), 2) for amount in amounts]

# Generate random account balances after the transaction, ensuring it's always higher than the amount
account_balances = [round(amount + random.uniform(1000, 100000), 2) for amount in amounts]

# Account types: savings, current, business
sender_account_types = random.choices(['savings', 'current', 'business'], k=n)
receiver_account_types = random.choices(['savings', 'current', 'business'], k=n)

# Transaction channel: online, ATM, branch, mobile
transaction_channels = random.choices(['online', 'ATM', 'branch', 'mobile'], k=n)

# Create the dataframe
data = {
    'transaction_id': transaction_ids,
    'timestamp': timestamps,
    'sender_id': senders,
    'sender_account_type': sender_account_types,
    'receiver_id': receivers,
    'receiver_account_type': receiver_account_types,
    'amount': amounts,
    'country': countries,
    'transaction_type': transaction_types,
    'transaction_status': transaction_status,
    'currency': currencies,
    'fraud_flag': fraud_flag,
    'transaction_fee': transaction_fees,
    'account_balance': account_balances,
    'transaction_channel': transaction_channels
}

df = pd.DataFrame(data)

# Save the dataframe to a CSV file
csv_file_path = './data/financial_crime_data.csv'
df.to_csv(csv_file_path, index=False)

print(f"Generated {n} rows of enhanced financial transaction data with additional columns and saved to CSV.")
