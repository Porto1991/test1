import pandas as pd

csv_file_path = './data/financial_crime_data.csv' 

df = pd.read_csv(csv_file_path)

high_value_transactions = df[df['amount'] > 10000]

high_value_transactions.to_csv('processed_transactions.csv', index=False)