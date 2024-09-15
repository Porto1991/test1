import pandas as pd
import numpy as np

# Read the CSV file
csv_file_path = './data/financial_crime_data.csv'  # Replace with the actual file path
df = pd.read_csv(csv_file_path)

# 1. Filtering Rows by Conditions

# 1.1 Filter by a single condition: transactions with amount > $10,000
high_value_transactions = df[df['amount'] > 10000]

# 1.2 Filter by multiple conditions: transactions with amount > $10,000 and completed
completed_high_value = df[(df['amount'] > 10000) & (df['transaction_status'] == 'completed')]

# 1.3 Filter using isin(): transactions that are either deposit or withdrawal
deposit_or_withdrawal = df[df['transaction_type'].isin(['deposit', 'withdrawal'])]

# 1.4 Filter based on string patterns: sender_id starting with "ACC00"
sender_acc_ids = df[df['sender_id'].str.contains('ACC00')]

# 1.5 Filter based on date: transactions after June 1, 2023
df['timestamp'] = pd.to_datetime(df['timestamp'])  # Ensure timestamp is datetime type
transactions_after_june = df[df['timestamp'] > '2023-06-01']

# 1.6 Filter using .query(): SQL-like queries for amount > $10,000 and currency USD
high_value_usd = df.query('amount > 10000 & currency == "USD"')

# 2. Replacing Values

# 2.1 Replace specific values: change 'failed' transaction status to 'incomplete'
df['transaction_status'] = df['transaction_status'].replace('failed', 'incomplete')

# 2.2 Replace multiple values at once: 'pending' -> 'in-progress', 'completed' -> 'done'
df['transaction_status'] = df['transaction_status'].replace({
    'pending': 'in-progress',
    'completed': 'done'
})

# 2.3 Replace based on condition: set fraud_flag = 1 for transactions over $40,000
df.loc[df['amount'] > 40000, 'fraud_flag'] = 1

# 2.4 Replace using regular expressions: sender IDs starting with "ACC00" -> "GENERIC_ACC"
df['sender_id'] = df['sender_id'].replace(r'^ACC00.*', 'GENERIC_ACC', regex=True)

# 2.5 Replace NaN/Null values: fill missing values in transaction_fee with mean
df['transaction_fee'] = df['transaction_fee'].fillna(df['transaction_fee'].mean())

# 3. Advanced Filtering Techniques

# 3.1 Filter using between(): transactions with amount between $5,000 and $20,000
transactions_in_range = df[df['amount'].between(5000, 20000)]

# 3.2 Filter rows with missing values: transaction_fee is missing (NaN)
missing_fees = df[df['transaction_fee'].isna()]

# 3.3 Complex filtering using apply(): filter where amount > $10,000 and fee < $100
custom_filter = df[df.apply(lambda x: x['amount'] > 10000 and x['transaction_fee'] < 100, axis=1)]

# 4. Replacing Column Names

# 4.1 Rename columns: change sender_id to sender_account, receiver_id to receiver_account
df = df.rename(columns={'sender_id': 'sender_account', 'receiver_id': 'receiver_account'})

# 4.2 Rename all columns: capitalize all column names
df.columns = df.columns.str.upper()

# 5. Filtering Specific Columns

# 5.1 Select specific columns: transaction_id, amount, and country
selected_columns = df[['TRANSACTION_ID', 'AMOUNT', 'COUNTRY']]

# 5.2 Drop a column: drop fraud_flag
df = df.drop(columns=['FRAUD_FLAG'])

# 6. Replacing Values Based on Custom Conditions

# 6.1 Replace transaction_channel with "online" if transaction_type is "transfer" and amount > $10,000
df['TRANSACTION_CHANNEL'] = np.where((df['TRANSACTION_TYPE'] == 'transfer') & (df['AMOUNT'] > 10000), 'online', df['TRANSACTION_CHANNEL'])

# 6.2 Replace part of a string: change "USD" to "US Dollars" in the currency column
df['CURRENCY'] = df['CURRENCY'].str.replace('USD', 'US Dollars')

# 7. Using replace() with mapping for multiple columns

# 7.1 Replace specific country codes with full names in the country column
country_mapping = {'US': 'United States', 'GB': 'United Kingdom', 'IN': 'India'}
df['COUNTRY'] = df['COUNTRY'].replace(country_mapping)

# Save the processed dataframe to a new CSV if needed
df.to_csv('processed_transactions.csv', index=False)

print("Data processing complete.")
